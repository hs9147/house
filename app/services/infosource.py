"""정보 출처 스캔 — 웹사이트·API·MCP 서버를 읽어 "무엇을 조회할 수 있는가"를 정리한다.

스캔 방법은 공개된 연구와 오픈소스에서 가져왔다.

  - **구조 먼저, 그림은 거든다.** 웹 에이전트 연구의 결론이 같다: 접근성 트리·DOM 같은
    구조가 기본이고(WebArena 2023, Playwright MCP의 aria snapshot), 화면 캡처를 비전 모델에
    함께 주면 메뉴·표의 배치처럼 구조에 안 드러나는 것이 보완된다(SeeAct ICML 2024,
    WebVoyager 2024, Set-of-Mark 2023). 그래서 HTTP로 받은 HTML의 구조가 기본이고,
    Playwright(기본 의존성)로 렌더링한 DOM·aria snapshot·캡처를 **더한다**(브라우저를 못 띄워도 돈다).
  - **조건 채우기는 LLM이 한 번 찾고, 찾은 것을 다시 쓴다**(Stagehand의 act + 캐시). 칸·버튼을 역할과
    접근성 이름(Playwright getByRole)으로 저장해 다음부터 LLM 없이 밟고, 화면이 바뀌어 맞지 않을 때만 다시
    묻는다(_Actor). 못 연 화면이 있으면 실패 기록(Playwright trace)을 남긴다.
  - **같은 출처 안에서, 깊이와 쪽수에 상한을 두고 돈다.** Crawl4AI·Firecrawl의 크롤 방식이다
    — sitemap.xml을 먼저 보고, robots.txt를 지키고, 결과를 마크다운으로 남긴다.
  - **API는 OpenAPI 문서를 찾아 읽는다**(잘 알려진 자리 몇 곳). 조회 가능한 정보 = GET 경로다.
  - **MCP는 tools/list가 곧 목록이다.** 읽기 도구와 쓰기 도구를 가른다(readOnlyHint, 이름).

LLM은 수집한 사실을 **정리**만 한다 — 메뉴 트리·페이지 성격·저장소 추천. 모델이 지어낸 주소는
버린다(실제로 받은 페이지·링크에 없는 URL). 모델이 없어도 결정론 결과가 남는다.

**내려받을 수 있는 파일**(같은 출처의 PDF·Office·한글·CSV)도 받아 저장소로 옮긴다. 저장 위치는
**유형마다** 따로 정한다(조회 정보 정리·문서·표·발표). 저장은 같은 주소를 늘 같은 자리에 쓰고,
내용이 같으면 건너뛰고 바뀌었으면 덮어쓴다 — 지난번에 썼는데 이번에 없는 파일은 휴지통으로
옮긴다. 파일 하나하나의 이력은 두지 않는다. 대신 **스캔 이력**(주소마다 결과·내용 해시)을 남겨
다음 스캔의 범위를 정한다: 지난번에 받은 화면은 상한 안에서 먼저 다시 보고, 없던 주소(404)는
한 번 쉬고, 바뀐 것만 새로 쓴다.

**요청 헤더(쿠키·토큰)는 요청을 보내는 그 순간에만 복호화한다.** 같은 출처로 가는 요청에만
붙이고(다른 호스트로 리다이렉트되면 떼어 낸다 — httpx는 Authorization만 떼고 Cookie는 그대로
넘긴다), 결과·감사·LLM 어디에도 값이 실리지 않는다.
"""
from __future__ import annotations

import base64
import binascii
import calendar
import copy
import csv
import difflib
import hashlib
import importlib.util
import io
import json
import math
import os
import re
import shutil
import socket
import ssl
import threading
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import InfoSource, InfoSourceQuery, InfoSourceScan
from ..security import decrypt_value, encrypt_value
from . import docsearch, jobs, llm, mcp_client, storage, telemetry

KINDS = ("web", "api", "mcp")
USER_AGENT = "gpaas-infosource/1.0"

MAX_PAGES = 30          # 한 번 스캔에서 받는 페이지 수
MAX_DEPTH = 2           # 시작 페이지에서 링크를 따라 들어가는 깊이
MAX_BYTES = 2_000_000   # 페이지 하나의 상한 — 넘으면 앞부분만 읽는다
TIMEOUT = 15.0
MAX_SHOTS = 4           # 브라우저로 캡처할 페이지 수(비전 모델에 함께 보낸다)
TEXT_CAP = 4000         # 페이지 본문 발췌 상한(저장되는 문서에 실린다)
STALE_SCAN_SECONDS = 15 * 60
MAX_FILES = 30                # 한 번 스캔에서 받는 내려받기 파일 수
MAX_FILE_BYTES = 20_000_000   # 파일 하나의 상한 — 넘으면 받지 않는다(잘린 파일은 열리지 않는다)
MAX_HISTORY = 30              # 출처마다 남기는 스캔 이력

# 내려받아 저장소로 옮기는 파일 — 색인이 본문을 읽는 형식만(그림·압축·실행 파일은 받지 않는다).
FILE_TYPES = {".pdf": "documents", ".doc": "documents", ".docx": "documents", ".hwp": "documents",
              ".hwpx": "documents", ".txt": "documents", ".xls": "sheets", ".xlsx": "sheets",
              ".csv": "sheets", ".ppt": "slides", ".pptx": "slides"}
# 주소에 확장자가 없는 내려받기(download.do?id=…)는 content-type으로 안다.
_FILE_CTYPES = {
    "application/pdf": ".pdf", "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/x-hwp": ".hwp", "application/haansofthwp": ".hwp", "application/vnd.hancom.hwp": ".hwp",
    "application/vnd.hancom.hwpx": ".hwpx", "text/csv": ".csv",
}
# 저장 유형 — 유형마다 저장 위치를 따로 정한다. 값은 (화면 이름, 저장소 안 폴더).
CATEGORIES = {"pages": ("조회 정보 정리", ""), "documents": ("문서 파일", "문서"),
              "sheets": ("표 파일", "표"), "slides": ("발표 파일", "발표"),
              "captures": ("조회 결과 페이지", "조회결과")}

# 따라가면 세션이 끊기거나 무언가를 바꾸는 링크 — 쿠키를 들고 도는 크롤러가 밟으면 안 된다.
_DANGEROUS_LINK = re.compile(r"log-?out|sign-?out|logoff|로그아웃|delete|remove|삭제", re.I)
_DOWNLOAD_SUFFIXES = (".pdf", ".zip", ".hwp", ".hwpx", ".doc", ".docx", ".xls", ".xlsx",
                      ".ppt", ".pptx", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".mp4", ".exe")
_NAV_HINT = re.compile(r"(^|[-_ ])(nav|navbar|menu|gnb|lnb|snb|sidebar|sitemap)([-_ ]|$)", re.I)
_NAV_ROLES = {"navigation", "menu", "menubar", "tree", "tablist"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
         "source", "track", "wbr"}
_OPENAPI_PATHS = ("/openapi.json", "/swagger.json", "/v3/api-docs", "/v2/api-docs",
                  "/swagger/v1/swagger.json", "/api-docs", "/api/openapi.json", "/docs/openapi.json")
# 쿼리에 이런 이름이 있으면 자격증명이 주소에 박혀 있다 — 주소는 화면·감사·LLM에 실린다.
_SECRET_PARAMS = ("key", "token", "secret", "password", "passwd", "pwd", "apikey", "access_token")
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
_FORBIDDEN_HEADERS = {"host", "content-length", "transfer-encoding", "connection"}
# 상위 도메인(.lge.com) 전체에 걸리는 SSO 쿠키 — EP 3.0은 CA SiteMinder다(SM*).
_SSO_COOKIE = re.compile(r"(^|;\s*)(SMSESSION|SMIDENTITY|SMSAVEDSESSION|SMCHALLENGE)\s*=", re.I)


class SourceError(ValueError):
    pass


class ScanBusy(SourceError):
    pass


# ---------------------------------------------------------------- 등록 값 검증

def check_url(url: str) -> str:
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SourceError("주소는 http:// 또는 https://로 시작해야 합니다.")
    names = [p.split("=", 1)[0].lower() for p in parts.query.split("&") if p]
    leaked = [n for n in names if any(s in n for s in _SECRET_PARAMS)]
    if leaked:
        raise SourceError(
            f"주소의 쿼리에 자격증명으로 보이는 값이 있습니다({', '.join(leaked)}) — 주소는 화면과 "
            "작업 로그에 남습니다. 값은 요청 헤더 칸에 넣으세요.")
    return url


def parse_headers(text: str) -> dict[str, str]:
    """`이름: 값`을 한 줄에 하나씩. 값은 그대로 두고 이름만 검사한다."""
    found: dict[str, str] = {}
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        name = name.strip()
        if not sep or not _HEADER_NAME.match(name):
            raise SourceError(f"헤더는 `이름: 값` 형식이어야 합니다: {name[:40]!r}")
        if name.lower() in _FORBIDDEN_HEADERS:
            raise SourceError(f"이 헤더는 지정할 수 없습니다: {name}")
        if name.lower() == "cookie" and (sso := _SSO_COOKIE.search(value)) and not get_settings().source_unattended:
            # 무인 수집을 켠 설치본만 받는다(PAAS_SOURCE_UNATTENDED). 받아도 값은 암호화해 두고, 이 출처의 주소로
            # 가는 요청에만 붙는다(_http_get·_browse) — 상위 도메인 쿠키지만 다른 사내 시스템으로는 가지 않는다.
            raise SourceError(
                f"SSO 쿠키({sso.group(2)})는 넣을 수 없습니다 — 그 사용자로 사내 시스템 전부에 "
                "들어갈 수 있는 값입니다. 이 사이트의 세션 쿠키만 넣거나 브라우저 스캔을 쓰세요"
                "(무인 수집을 켠 설치본만 받습니다 — PAAS_SOURCE_UNATTENDED).")
        found[name] = value.strip()
    return found


def encrypt_headers(headers: dict[str, str]) -> str | None:
    return encrypt_value(json.dumps(headers, ensure_ascii=False)) if headers else None


def header_names(row: InfoSource) -> list[str]:
    return sorted(_headers(row))


def _headers(row: InfoSource) -> dict[str, str]:
    if not row.headers_encrypted:
        return {}
    try:
        data = json.loads(decrypt_value(row.headers_encrypted))
    except Exception:  # noqa: BLE001 — 키가 바뀌었으면 헤더 없이 돈다(값을 추측하지 않는다)
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


# ---------------------------------------------------------------- HTTP 경계

def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _http_get(url: str, headers: dict[str, str], origin: str,
              limit: int = MAX_BYTES) -> tuple[int, str, str, bytes]:
    """테스트에서 monkeypatch하는 실제 HTTP 경계 — (상태, 최종 URL, content-type, 본문).

    리다이렉트를 직접 따른다: 헤더는 **등록한 출처로 가는 요청에만** 붙인다. 본문은 limit까지만
    읽는다(화면은 앞부분이면 충분하고, 파일은 부르는 쪽이 길이로 잘렸는지 본다).
    """
    current = url
    # 인증서는 OS 저장소로 검증한다 — httpx 기본(certifi)은 사내 루트 CA를 모른다. Windows에서
    # 표준 ssl의 기본 컨텍스트가 시스템 저장소(ROOT·CA)를 읽는다(pu-gps4.lge.com에서 확인).
    with httpx.Client(timeout=TIMEOUT, follow_redirects=False,
                      verify=ssl.create_default_context()) as client:
        for _ in range(6):
            sent = {"user-agent": USER_AGENT}
            if _origin(current) == origin:
                sent.update(headers)
            with client.stream("GET", current, headers=sent) as res:
                if res.status_code in (301, 302, 303, 307, 308) and res.headers.get("location"):
                    current = urljoin(current, res.headers["location"])
                    continue
                body = b""
                for chunk in res.iter_bytes():
                    body += chunk
                    if len(body) >= limit:
                        break
                return res.status_code, current, res.headers.get("content-type", ""), body
    raise SourceError(f"리다이렉트가 너무 많습니다: {url}")


def _decode(body: bytes, content_type: str) -> str:
    """헤더의 charset → HTML의 meta charset → utf-8. 사내 사이트에 EUC-KR이 아직 많다."""
    match = re.search(r"charset=([\w-]+)", content_type, re.I) or re.search(
        rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.I)
    charset = match.group(1) if match else "utf-8"
    if isinstance(charset, bytes):
        charset = charset.decode("ascii", "ignore")
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- HTML 읽기

class _Page(HTMLParser):
    """페이지 한 장에서 메뉴·제목·표 머리글·입력 칸·본문을 뽑는다(표준 라이브러리만)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.links: list[dict] = []
        self.headings: list[str] = []
        self.tables: list[list[str]] = []
        self.fields: list[str] = []
        self.has_password = False
        self._text: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._skip = 0
        self._capture: dict | None = None   # 지금 모으는 글자의 자리(a·h·th·title·label)

    @property
    def in_nav(self) -> bool:
        return any(flag for _, flag in self._stack)

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        nav = (tag == "nav" or a.get("role", "").lower() in _NAV_ROLES
               or bool(_NAV_HINT.search(f"{a.get('class', '')} {a.get('id', '')}")))
        if tag not in _VOID:
            self._stack.append((tag, nav))
        if tag == "a" and a.get("href"):
            self._capture = {"kind": "a", "href": a["href"], "text": [], "nav": self.in_nav}
        elif tag in ("h1", "h2", "h3", "title", "th", "label"):
            self._capture = {"kind": tag, "text": []}
            if tag == "th" and (not self.tables or self._new_table):
                self.tables.append([])
                self._new_table = False
        elif tag == "table":
            self._new_table = True
        elif tag in ("input", "select", "textarea"):
            kind = a.get("type", "text").lower()
            if kind == "password":
                self.has_password = True
            if kind not in ("hidden", "submit", "button", "password", "image", "reset"):
                label = a.get("aria-label") or a.get("placeholder") or a.get("title") or a.get("name")
                if label:
                    self.fields.append(label.strip()[:60])

    _new_table = False

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template") and self._skip:
            self._skip -= 1
        cap = self._capture
        if cap and (cap["kind"] == tag or (cap["kind"] == "a" and tag == "a")):
            text = " ".join("".join(cap["text"]).split())
            if cap["kind"] == "a":
                self.links.append({"href": cap["href"], "text": text[:80], "nav": cap["nav"]})
            elif tag == "title":
                self.title = text[:200]
            elif tag == "th" and self.tables and text:
                if len(self.tables[-1]) < 20:
                    self.tables[-1].append(text[:40])
            elif tag == "label" and text:
                self.fields.append(text[:60])
            elif text:
                self.headings.append(text[:120])
            self._capture = None
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                del self._stack[i:]
                break

    def handle_data(self, data):
        if self._skip:
            return
        if self._capture is not None:
            self._capture["text"].append(data)
        if data.strip():
            self._text.append(data.strip())

    def text(self) -> str:
        return " ".join(" ".join(self._text).split())[:TEXT_CAP]


def _normalize(base: str, href: str) -> str | None:
    href = href.strip()
    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
        return None
    parts = urlsplit(urljoin(base, href))
    if parts.scheme not in ("http", "https"):
        return None
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", parts.query, ""))


def _read_page(url: str, html: str) -> dict:
    parser = _Page()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 — 깨진 HTML도 읽은 데까지는 쓴다
        pass
    links, seen = [], set()
    for link in parser.links:
        target = _normalize(url, link["href"])
        if not target or target in seen:
            continue
        seen.add(target)
        links.append({"url": target, "text": link["text"], "nav": link["nav"]})
    return {
        "url": url,
        "title": parser.title,
        "headings": parser.headings[:30],
        "tables": [t for t in parser.tables if t][:10],
        "fields": list(dict.fromkeys(parser.fields))[:30],
        "requires_login": parser.has_password,
        "links": links[:200],
        "text": parser.text(),
    }


# ---------------------------------------------------------------- 웹 크롤

def _robots(origin: str, headers: dict) -> tuple[RobotFileParser, list[str]]:
    robots = RobotFileParser()
    sitemaps: list[str] = []
    try:
        status, _, _, body = _http_get(f"{origin}/robots.txt", headers, origin)
    except (httpx.HTTPError, SourceError):
        status, body = 0, b""
    lines = _decode(body, "").splitlines() if status == 200 else []
    robots.parse(lines)  # 없으면 전부 허용
    sitemaps = [ln.split(":", 1)[1].strip() for ln in lines if ln.lower().startswith("sitemap:")]
    return robots, sitemaps


def _sitemap_urls(origin: str, extra: list[str], headers: dict) -> list[str]:
    found: list[str] = []
    for url in [*extra, f"{origin}/sitemap.xml"][:3]:
        try:
            status, _, _, body = _http_get(url, headers, origin)
        except (httpx.HTTPError, SourceError):
            continue
        if status != 200:
            continue
        for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", _decode(body, ""))[:MAX_PAGES * 2]:
            if _origin(loc) == origin and loc not in found:
                found.append(loc)
    return found


def _file_ext(url: str, ctype: str = "") -> str:
    """받을 파일의 확장자 — 주소의 확장자, 없으면 content-type. 받지 않는 형식이면 ""."""
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix in FILE_TYPES:
        return suffix
    return _FILE_CTYPES.get(ctype.split(";")[0].strip().lower(), "")


def _crawl(start: str, headers: dict, known: dict | None = None, step=lambda _t: None) -> dict:
    """같은 출처 안을 돈다. known은 지난 스캔의 주소별 결과(scan_history) — 범위를 정하는 데 쓴다.
    step은 진행 기록(progress) — 화면이 스캔하는 동안 실시간으로 보인다."""
    origin = _origin(start)
    known = known or {}
    robots, sitemap_hint = _robots(origin, headers)
    sitemap = _sitemap_urls(origin, sitemap_hint, headers)
    # 지난번에 받은 화면 — 링크 순서가 조금 바뀌어도 상한 밖으로 밀려나 "사라진" 것처럼 보이지 않게
    # 메뉴 다음 차례로 다시 본다.
    revisit = [(u, min(int(k.get("depth") or 1), MAX_DEPTH)) for u, k in known.items()
               if k.get("kind") == "page" and k.get("status") == "ok" and _origin(u) == origin]
    queue: list[tuple[str, int]] = [(start, 0)]
    seen: set[str] = set()
    pages: list[dict] = []
    skipped: list[dict] = []
    downloads: dict[str, dict] = {}
    while queue and len(pages) < MAX_PAGES:
        url, depth = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        if not robots.can_fetch(USER_AGENT, url):
            skipped.append({"url": url, "reason": "robots.txt가 막음"})
            continue
        # 지난번에 없던 주소는 한 번 쉰다 — 쪽수 상한을 살아 있는 화면에 쓴다. 쉰 다음 스캔에서는
        # 다시 본다(이력에 "쉼"으로 남아 404가 아니게 된다).
        if url != start and known.get(url, {}).get("status") in ("HTTP 404", "HTTP 410"):
            skipped.append({"url": url, "reason": "지난 스캔에서 없던 주소 — 이번에는 건너뜀",
                            "status": "rested"})
            continue
        try:
            status, final, ctype, body = _http_get(url, headers, origin)
        except (httpx.HTTPError, SourceError) as e:
            skipped.append({"url": url, "reason": f"요청 실패: {e}"[:200]})
            continue
        if status >= 400:
            skipped.append({"url": url, "reason": f"HTTP {status}"})
            continue
        if "html" not in ctype.lower():
            if _file_ext(final, ctype) and _origin(final) == origin:
                # 확장자 없이 파일을 주는 주소 — 화면이 아니라 내려받기다. 잘렸으면 다시 받는다.
                downloads.setdefault(final, {"url": final, "text": "", "page": "",
                                             "body": body if len(body) < MAX_BYTES else None,
                                             "ctype": ctype})
                continue
            skipped.append({"url": url, "reason": f"HTML 아님({ctype.split(';')[0] or '?'})"})
            continue
        page = _read_page(final, _decode(body, ctype))
        step(f"화면 {len(pages) + 1}/{MAX_PAGES} · {page['title'] or final}")
        # 로그인 화면으로 돌려보내졌으면 그 페이지는 로그인 페이지다 — 헤더(쿠키)가 필요하다.
        if final != url and re.search(r"login|signin|sso|auth", final, re.I):
            page["requires_login"] = True
        page["depth"] = depth
        pages.append(page)
        if _origin(final) != origin:
            continue
        nav, rest = [], []
        for link in page["links"]:
            target = link["url"]
            if (_origin(target) != origin or target in seen
                    or _DANGEROUS_LINK.search(f"{target} {link['text']}")):
                continue
            if _file_ext(target):
                # 내려받기는 깊이와 상관없이 모은다 — 화면 쪽수 상한에 들지 않는다.
                downloads.setdefault(target, {"url": target, "text": link["text"], "page": final})
                continue
            if urlsplit(target).path.lower().endswith(_DOWNLOAD_SUFFIXES):
                continue
            (nav if link["nav"] else rest).append((target, depth + 1))
        if depth >= MAX_DEPTH:
            continue
        # 메뉴 링크가 먼저다 — 상한 안에서 사이트의 뼈대를 먼저 본다. 그다음이 지난번에 받은 화면.
        queue += nav
        if depth == 0:
            queue += [r for r in revisit if r[0] not in seen]
        queue += rest
        if depth == 0:
            queue.extend((u, 1) for u in sitemap if u not in seen)
    return {"origin": origin, "pages": pages, "skipped": skipped[:50],
            "downloads": list(downloads.values()),
            "sitemap": len(sitemap), "limits": {"pages": MAX_PAGES, "depth": MAX_DEPTH}}


# ---------------------------------------------------------------- 내려받기 파일

def _file_dir(source_id: int) -> Path:
    """받은 파일을 저장 전까지 두는 자리 — 저장은 사람이 정하는 다음 단계라 그 사이에 둔다."""
    root = Path(get_settings().storage_root or "./data/storage").resolve()
    return root / ".infosource" / "files" / str(source_id)


def _file_name(url: str, text: str, ext: str) -> str:
    """저장소에 둘 이름 — 주소의 파일 이름, 없으면 링크 글자. 같은 주소는 늘 같은 이름이다."""
    base = Path(unquote(urlsplit(url).path)).name
    stem = Path(base).stem if Path(base).suffix.lower() == ext else (text or Path(base).stem)
    return _folder_name(stem or "file")[:80] + ext


def _download(downloads: list[dict], headers: dict, origin: str,
              limit: int = MAX_FILES, step=lambda _t: None) -> tuple[list[dict], list[dict]]:
    """모은 내려받기 링크를 받는다 — (받은 것[data 포함], 받지 않은 것)."""
    got, skipped = [], []
    for d in downloads[limit:]:
        skipped.append({"url": d["url"], "reason": f"파일 수 상한({limit}개)을 넘음"})
    for d in downloads[:limit]:
        body, ctype = d.get("body"), d.get("ctype", "")
        if body is None:
            step(f"파일 받는 중 · {d.get('text') or Path(urlsplit(d['url']).path).name or d['url']}")
            try:
                status, final, ctype, body = _http_get(d["url"], headers, origin, limit=MAX_FILE_BYTES)
            except (httpx.HTTPError, SourceError) as e:
                skipped.append({"url": d["url"], "reason": f"요청 실패: {e}"[:200]})
                continue
            if status >= 400:
                skipped.append({"url": d["url"], "reason": f"HTTP {status}"})
                continue
            if "html" in ctype.lower():
                # 파일 대신 화면이 왔다 — 대개 로그인 화면이다.
                skipped.append({"url": d["url"], "reason": "파일 대신 화면이 옴(로그인이 필요할 수 있음)"})
                continue
        if len(body) >= MAX_FILE_BYTES:
            skipped.append({"url": d["url"], "reason": f"파일이 너무 큼({MAX_FILE_BYTES // 1_000_000}MB 이상)"})
            continue
        ext = d.get("ext") or _file_ext(d["url"], ctype)
        if not ext or not body:
            skipped.append({"url": d["url"], "reason": "받지 않는 형식이거나 빈 파일"})
            continue
        got.append({"url": d["url"], "name": d.get("name") or _file_name(d["url"], d.get("text", ""), ext),
                    "text": d.get("text", ""), "page": d.get("page", ""), "ext": ext, "data": body})
    return got, skipped


def _stage(source_id: int, items: list[dict]) -> tuple[list[dict], list[str]]:
    """받은 파일을 내용 해시 이름으로 둔다. **같은 내용은 한 벌만** — 주소가 달라도 하나로 친다.

    이번 스캔에 없는 파일은 지운다(받아 둔 자리에 지난 스캔의 찌꺼기가 쌓이지 않게).
    """
    out_dir = _file_dir(source_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    files, notes, by_sha = [], [], {}
    for item in items:
        data = item.pop("data")
        sha = hashlib.sha256(data).hexdigest()
        if sha in by_sha:
            notes.append(f"내용이 같은 파일을 하나로 합쳤습니다: {item['url']} = {by_sha[sha]}")
            continue
        by_sha[sha] = item["url"]
        (out_dir / f"{sha}{item['ext']}").write_bytes(data)
        files.append({**item, "sha": sha, "size": len(data),
                      "category": item.get("category") or FILE_TYPES.get(item["ext"], "documents")})
    keep = {f"{f['sha']}{f['ext']}" for f in files}
    for old in out_dir.iterdir():
        if old.name not in keep:
            old.unlink(missing_ok=True)
    return files, notes


def staged_file(row: InfoSource, f: dict) -> Path:
    return _file_dir(row.id) / f"{f['sha']}{f['ext']}"


# ---------------------------------------------------------------- 브라우저

TRACE_NAME = "trace.zip"


def browser_available() -> bool:
    """Playwright가 설치돼 있는가(requirements의 기본 의존성). 브라우저 바이너리까지는 실제로 띄울 때 안다."""
    return importlib.util.find_spec("playwright") is not None


def _launch(pw, trust: list[str] = ()):
    """내장 Chromium → 서버에 설치된 Edge → Chrome. 사내망에서 내장 브라우저를 내려받지 못해도 깔린 Edge로
    돈다(실측: 내장이 없는 PC에서 msedge·chrome 채널은 바로 떴다). → (브라우저, 무엇으로 띄웠나).
    trust는 연 사이트 중 OS 저장소로 검증된 인증서(os_trusted)의 공개키 — 브라우저가 사내 루트 CA를 몰라도 받는다."""
    errors = []
    args = [f"--ignore-certificate-errors-spki-list={','.join(trust)}"] if trust else []
    for channel in ("", "msedge", "chrome"):
        try:
            return (pw.chromium.launch(**({"channel": channel} if channel else {}), **({"args": args} if args else {})),
                    channel or "chromium")
        except Exception as e:  # noqa: BLE001 — 다음 것으로
            errors.append(f"{channel or 'chromium'}: {str(e).splitlines()[0][:120] if str(e) else type(e).__name__}")
    raise SourceError("브라우저를 띄우지 못했습니다 — " + "; ".join(errors)
                      + " (서버에서 python -m playwright install --only-shell chromium)")


def os_trusted(urls) -> list[str]:
    """https 주소의 서버 인증서를 **OS 저장소로** 검증하고(_http_get과 같은 기준 — 사내 루트 CA를 안다), 통과한
    인증서의 공개키 해시(SPKI SHA-256, base64)를 돌려준다. 브라우저(내장 Chromium)는 사내 루트 CA를 몰라
    ERR_CERT_AUTHORITY_INVALID로 멈추는데(실측 pu-gps4.lge.com), 검증을 통째로 끄면(ignore_https_errors) 아무
    인증서나 받는다. 대신 **방금 OS가 검증한 그 서버 인증서만** 받게 한다 — Chromium의
    --ignore-certificate-errors-spki-list는 제시된 사슬에 이 키가 있을 때만 오류를 넘긴다. 검증에 실패한 호스트는
    넣지 않는다(브라우저도 그대로 멈춘다)."""
    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: PLC0415

    out = []
    hosts = {(p.hostname, p.port or 443) for p in (urlsplit(u) for u in urls)
             if p.scheme == "https" and p.hostname}
    for host, port in sorted(hosts):
        try:
            with socket.create_connection((host, port), timeout=TIMEOUT) as raw, \
                    ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
        except (OSError, ssl.SSLError, ValueError):
            continue
        spki = x509.load_der_x509_certificate(der).public_key().public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        out.append(base64.b64encode(hashlib.sha256(spki).digest()).decode())
    return out


def _markdown(html: str) -> str:
    """렌더링한 화면 → 마크다운. 스크립트·스타일·틀·머리(head)는 버리고 표·제목·링크는 둔다(그림은 뺀다)."""
    from markdownify import markdownify  # noqa: PLC0415

    html = re.sub(r"<(head|style)\b.*?</\1\s*>", "", _HTML_DROP.sub("", html), flags=re.I | re.S)
    md = markdownify(html, heading_style="ATX", strip=["img"])
    return re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in md.splitlines())).strip()


def _shot_dir(source_id: int) -> Path:
    root = Path(get_settings().storage_root or "./data/storage").resolve()
    # 점으로 시작하는 폴더 — 색인·목록에서 빠진다(docsearch.skip_dir).
    return root / ".infosource" / str(source_id)


def _browse(source_id: int, urls: list[str], headers: dict, origin: str, extra: list[str] = (),
            prepare=None) -> dict:
    """렌더링한 DOM·aria snapshot·캡처. 실패하면 이유만 남기고 HTTP 결과로 간다. extra는 캡처 없이 그리기만 할
    화면(「페이지」로 받는 화면 — HTML만 쓴다). prepare(url, page)는 extra 화면을 연 뒤 읽기 전에 부른다(조건 채우기,
    _Actor).

    열지 못한 화면이 있으면 **실패 기록(trace)** 을 남긴다 — 단계마다의 화면·DOM·요청이 담겨, 왜 못 열었는지
    다시 돌려 보지 않고 본다. 요청 헤더(세션 쿠키)를 단 출처는 남기지 않는다: trace에는 요청 헤더가 그대로
    실리는데, 헤더 값은 등록한 뒤로 어디에도 내보내지 않는다."""
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    out_dir = _shot_dir(source_id)
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    rendered: list[dict] = []
    failed = False
    trust = os_trusted([*urls, *extra])
    with sync_playwright() as pw:
        browser, name = _launch(pw, trust)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900},
                                          user_agent=USER_AGENT)

            def attach(route, request):
                # 같은 출처에만 헤더를 붙인다 — extra_http_headers는 모든 호스트에 붙는다.
                if _origin(request.url) == origin and headers:
                    route.continue_(headers={**request.headers, **headers})
                else:
                    route.continue_()

            context.route("**/*", attach)
            if not headers:
                context.tracing.start(screenshots=True, snapshots=True)
            page = context.new_page()
            plan = [(u, True) for u in urls[:MAX_SHOTS]]
            # 캡처한 화면이어도 다시 연다 — 조건을 채운 뒤의 화면을 읽는다
            plan += [(u, False) for u in dict.fromkeys(extra)]
            for i, (url, shoot) in enumerate(plan):
                try:
                    page.goto(url, wait_until="networkidle", timeout=int(TIMEOUT * 1000))
                    if not shoot:
                        if prepare is not None:
                            prepare(url, page)
                        rendered.append({"url": url, "html": page.content()})
                        continue
                    shot = out_dir / f"{i}.jpg"
                    page.screenshot(path=str(shot), type="jpeg", quality=60)
                    try:
                        aria = page.locator("body").aria_snapshot()
                    except Exception:  # noqa: BLE001 — 옛 Playwright에는 없다
                        aria = ""
                    rendered.append({"url": url, "shot": i, "aria": aria[:6000],
                                     "html": page.content()})
                except Exception as e:  # noqa: BLE001
                    rendered.append({"url": url, "error": str(e)[:200]})
                    # 실패한 탭은 브라우저 오류 화면(chrome-error://)으로 넘어가는 중일 수 있다 — 그 이동이 다음
                    # 화면 열기를 끊으므로(Edge 실측) 새 탭으로 바꾼다.
                    page.close()
                    page = context.new_page()
            failed = not headers and any(r.get("error") for r in rendered)
            if not headers:
                context.tracing.stop(path=str(out_dir / TRACE_NAME) if failed else None)
        finally:
            browser.close()
    return {"pages": rendered, "browser": name, "trace": failed}


def _server_pages(row: InfoSource) -> tuple[dict[str, dict], list[str]]:
    """「페이지」로 받기로 한 화면 중 서버가 주소로 여는 것 — 조건은 서버가 채운다(_Actor). 메뉴를 눌러야 뜨는
    화면(길이 있는 화면)은 북마크(브라우저 스캔)가 받는다. 화면에는 지난 수집일(last)이 붙어 온다(@last)."""
    out, notes = {}, []
    for s in served_screens(row):
        if s.get("collect") != "page":
            continue
        if s.get("path"):
            notes.append(f"페이지 · {s['screen']}: 메뉴를 눌러야 열리는 화면이라 서버는 받지 않았습니다"
                         " — 북마크(브라우저 스캔)로 받으세요")
        else:
            out[s["url"]] = s
    return out, notes


def _server_capture(screen: dict, url: str, html: str) -> dict | None:
    """서버가 그린 화면 → 북마크가 담은 조회 결과 페이지와 같은 모양(_capture_files가 받는다)."""
    markdown = _markdown(html)
    if not markdown:
        return None
    title = re.search(r"<title[^>]*>(.*?)</title\s*>", html, re.I | re.S)
    return {"screen": screen["screen"], "url": url, "kind": "list", "label": "",
            "title": " ".join(title.group(1).split())[:200] if title else "",
            "markdown": markdown[:MAX_CAPTURE_CHARS],
            "html": html[:MAX_CAPTURE_HTML] if screen.get("page_format") == "md_html" else ""}


# ---------------------------------------------------------------- 서버가 조건을 채운다

ACT_PROMPT = """사내 업무 사이트의 조회 화면이다. 조회 조건 칸을 채우고 조회 버튼을 눌러 결과를 보려 한다. 아래 '화면의
접근성 트리'에서 조건마다 채울 칸과 누를 조회 버튼을 고른다. 역할(role)과 이름(name)은 트리에 적힌 그대로 쓴다 —
트리에 없는 것을 지어내지 마라. 같은 조건이 두 번이면(기간의 시작·끝) 서로 다른 칸을 시작, 끝 순서로 고른다.
조회 버튼은 결과를 보여 주기만 하는 버튼이다(저장·삭제·등록·승인처럼 무언가를 바꾸는 버튼은 고르지 않는다).
출력은 JSON 객체 하나다(설명·코드펜스 없이).
{{"fill": [{{"i": 조건 번호, "role": "textbox|searchbox|combobox|spinbutton|listbox", "name": "칸 이름"}}],
 "submit": {{"role": "button|link", "name": "버튼 이름"}}}}

조건:
{fields}
{hint}
화면의 접근성 트리:
{aria}
"""
ACT_ROLES = {"textbox", "searchbox", "combobox", "spinbutton", "listbox"}
SUBMIT_ROLES = {"button", "link"}
# 무언가를 바꾸는 버튼 — 조회 버튼으로 받지 않는다(북마크의 MUTATE_TEXT와 같은 낱말)
_MUTATE = re.compile(r"저장|삭제|등록|수정|승인|반려|결재|상신|전송|제출|발송|취소|확정|신청|반영|초기화|로그아웃|save|"
                     r"delete|remove|insert|update|modify|edit|approve|reject|submit|send|cancel|reset|logout|sign ?out",
                     re.I)


class _Stale(Exception):
    """저장한 동작이 지금 화면과 맞지 않는다(칸·버튼이 없거나 여럿) — LLM에 다시 묻는다."""


def _actions_file(source_id: int) -> Path:
    # 캡처 폴더(_shot_dir) 옆 — 그 폴더는 스캔마다 비운다
    return _shot_dir(source_id).parent / f"{source_id}.actions.json"


def _date_value(value: str, current: str, kind: str) -> str:
    """상대 날짜(@today-1m)·지난 수집일(2026-10-01)을 그 칸의 모양으로 — 북마크의 dateValue와 같다."""
    m = re.fullmatch(r"@today(?:([+-]\d+)([dmy]))?", value, re.I)
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
    if iso:
        d = date(int(iso[1]), int(iso[2]), int(iso[3]))
    elif not m:
        return value
    else:
        n, unit, d = int(m[1] or 0), (m[2] or "").lower(), date.today()
        if unit == "d":
            d = d + timedelta(days=n)
        elif unit in ("m", "y"):
            months = d.year * 12 + d.month - 1 + (n if unit == "m" else n * 12)
            y, mo = divmod(months, 12)
            d = date(y, mo + 1, min(d.day, calendar.monthrange(y, mo + 1)[1]))
    y, mo, da = f"{d.year:04d}", f"{d.month:02d}", f"{d.day:02d}"
    if kind == "date":
        return f"{y}-{mo}-{da}"
    sep = re.search(r"\d{4}([./-])\d{1,2}", current) or re.search(r"[yY]{4}([./-])[mM]{2}", current)
    if sep:
        return sep[1].join((y, mo, da))
    if re.fullmatch(r"\d{8}|[yY]{4}[mM]{2}[dD]{2}", current):
        return y + mo + da
    return f"{y}-{mo}-{da}"


def _condition_value(raw: str, screen: dict) -> str:
    """@last|대신 — 이 화면을 지난번에 빠짐없이 받은 날, 처음이면 | 뒤의 값(북마크의 since와 같다)."""
    m = re.fullmatch(r"@last(?:\|(.*))?", (raw or "").strip(), re.I)
    if not m:
        return raw or ""
    return screen.get("last") or (m[1] or "").strip()


def _plan_in(data: dict, need: set[int]) -> dict | None:
    """LLM이 고른 동작 — 역할·이름의 모양만 보고, 값이 있는 조건이 다 칸을 얻었는지, 버튼이 바꾸는 버튼이 아닌지."""
    fill = []
    for f in data.get("fill") if isinstance(data.get("fill"), list) else []:
        if not isinstance(f, dict):
            continue
        i, role, name = f.get("i"), _s(f.get("role"), 40), _s(f.get("name"), 120)
        if isinstance(i, int) and i in need and role in ACT_ROLES and name:
            fill.append({"i": i, "role": role, "name": name})
    sub = data.get("submit") if isinstance(data.get("submit"), dict) else {}
    role, name = _s(sub.get("role"), 40), _s(sub.get("name"), 120)
    if role not in SUBMIT_ROLES or not name or _MUTATE.search(name) or _DANGEROUS_LINK.search(name):
        return None
    if {f["i"] for f in fill} != need:
        return None
    return {"fill": fill, "submit": {"role": role, "name": name}}


def _act(page, plan: dict, screen: dict) -> None:
    """저장한 동작을 밟는다 — 칸마다 그 역할·이름의 요소가 꼭 하나여야 한다(아니면 _Stale)."""
    from playwright.sync_api import Error as PlaywrightError  # noqa: PLC0415

    conditions = screen["conditions"]
    for f in plan["fill"]:
        loc = page.get_by_role(f["role"], name=f["name"], exact=True)
        if loc.count() != 1:
            raise _Stale(f"{conditions[f['i']]['field']} 칸({f['role']} \"{f['name']}\")이 {loc.count()}개")
        tag, kind, current = loc.evaluate(
            "el => [el.tagName, (el.type || '').toLowerCase(), el.value || el.getAttribute('placeholder') || '']")
        value = _date_value(_condition_value(conditions[f["i"]].get("value"), screen), current, kind)
        if tag == "SELECT":
            loc.select_option(label=value)
        else:
            loc.fill(value)
    sub = plan["submit"]
    button = page.get_by_role(sub["role"], name=sub["name"], exact=True)
    if button.count() != 1:
        raise _Stale(f"조회 버튼({sub['role']} \"{sub['name']}\")이 {button.count()}개")
    button.click()
    try:
        page.wait_for_load_state("networkidle", timeout=int(TIMEOUT * 1000))
    except PlaywrightError:
        pass   # 계속 요청하는 화면 — 그려진 데까지 읽는다


class _Actor:
    """조건이 있는 「페이지」 화면 — 저장한 동작대로 칸을 채우고 조회를 누른다. 저장한 것이 없거나 지금 화면과
    맞지 않을 때만 LLM이 접근성 트리를 보고 칸·버튼을 찾고, 찾은 것은 저장해 다음부터 LLM 없이 쓴다(Stagehand의
    act + 캐시). LLM에는 조건의 칸 이름만 간다 — 값은 보내지 않는다(조회어에 무엇이 들어 있을지 모른다).
    저장하는 것은 역할·이름뿐이다(값은 매번 조건에서 — 상대 날짜는 그날 기준으로 풀린다)."""

    def __init__(self, db: Session, source_id: int, screens: dict[str, dict], notes: list[str]):
        self.db, self.source_id, self.screens, self.notes = db, source_id, screens, notes
        try:
            self.saved = json.loads(_actions_file(source_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.saved = {}
        self.changed = False

    @staticmethod
    def signature(screen: dict) -> str:
        """조건 칸이나 버튼 힌트가 바뀌면 저장한 동작은 버린다."""
        key = [[c["field"] for c in screen["conditions"] if c.get("value")], (screen.get("hints") or {}).get("search")]
        return hashlib.sha1(json.dumps(key, ensure_ascii=False).encode()).hexdigest()[:12]

    def _ask(self, page, screen: dict, need: set[int]) -> dict:
        provider = llm.default_provider(self.db)
        if provider is None:
            raise SourceError("기본 LLM 프로바이더가 없어 조건 칸을 찾지 못했습니다")
        try:
            aria = page.locator("body").aria_snapshot()
        except Exception:  # noqa: BLE001 — 옛 Playwright에는 없다
            aria = ""
        hint = (screen.get("hints") or {}).get("search")
        text = ACT_PROMPT.format(
            fields="\n".join(f"{i}. {c['field']}" for i, c in enumerate(screen["conditions"]) if i in need),
            hint=f"조회 버튼 힌트: {hint}\n" if hint else "", aria=aria[:12000])
        plan = _plan_in(_parse(llm.chat_completion(provider, [{"role": "user", "content": text}], self.db)), need)
        if plan is None:
            telemetry.signal("plan_rejected")
            raise SourceError("LLM이 조건 칸·조회 버튼을 찾지 못했습니다(고른 것이 화면에 맞지 않거나 바꾸는 버튼이었습니다)")
        return plan

    def __call__(self, url: str, page) -> None:
        screen = self.screens.get(url)
        need = {i for i, c in enumerate((screen or {}).get("conditions") or []) if c.get("value")}
        if not need:
            return
        sig, saved = self.signature(screen), self.saved.get(url)
        if saved and saved.get("sig") == sig:
            try:
                _act(page, saved, screen)
                return
            except _Stale as e:
                self.notes.append(f"페이지 · {screen['screen']}: 저장한 동작이 화면과 맞지 않아({e}) LLM이 다시 찾았습니다")
                page.goto(url, wait_until="networkidle", timeout=int(TIMEOUT * 1000))
        plan = self._ask(page, screen, need)
        try:
            _act(page, plan, screen)
        except _Stale as e:
            telemetry.signal("plan_mismatch")
            raise SourceError(f"LLM이 고른 칸·버튼이 화면에 맞지 않습니다: {e}")
        self.saved[url] = {"sig": sig, **plan, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        self.changed = True
        self.notes.append(f"페이지 · {screen['screen']}: LLM이 조건 칸·조회 버튼을 찾아 저장했습니다 — 다음부터는 LLM 없이 "
                          "채웁니다")

    def save(self) -> None:
        if self.changed:
            path = _actions_file(self.source_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(self.saved, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- API·MCP

def _json_of(url: str, headers: dict, origin: str):
    try:
        status, _, ctype, body = _http_get(url, headers, origin)
    except (httpx.HTTPError, SourceError):
        return None
    if status != 200:
        return None
    try:
        return json.loads(_decode(body, ctype))
    except ValueError:
        return None


def _shape(value, depth: int = 0):
    """JSON 값의 모양 — 키와 타입만(값은 싣지 않는다)."""
    if isinstance(value, dict):
        if depth >= 2:
            return "object"
        return {k: _shape(v, depth + 1) for k, v in list(value.items())[:30]}
    if isinstance(value, list):
        return [_shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def _ref(spec: dict, schema: dict) -> dict:
    ref = schema.get("$ref", "") if isinstance(schema, dict) else ""
    if ref.startswith("#/"):
        node = spec
        for part in ref[2:].split("/"):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        return node if isinstance(node, dict) else {}
    return schema if isinstance(schema, dict) else {}


def _fields_of(spec: dict, schema: dict) -> list[str]:
    schema = _ref(spec, schema)
    if schema.get("type") == "array":
        schema = _ref(spec, schema.get("items") or {})
    return list((schema.get("properties") or {}).keys())[:20]


def _scan_api(url: str, headers: dict) -> dict:
    origin = _origin(url)
    spec, found_at = None, ""
    for candidate in [url, *(origin + p for p in _OPENAPI_PATHS)]:
        data = _json_of(candidate, headers, origin)
        if isinstance(data, dict) and ("openapi" in data or "swagger" in data) and "paths" in data:
            spec, found_at = data, candidate
            break
    if spec is None:
        sample = _json_of(url, headers, origin)
        return {"openapi": "", "title": "", "endpoints": [],
                "sample_shape": _shape(sample) if sample is not None else None}
    endpoints = []
    for path, ops in (spec.get("paths") or {}).items():
        if not isinstance(ops, dict):
            continue
        for method, op in ops.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete") or not isinstance(op, dict):
                continue
            ok = (op.get("responses") or {}).get("200") or (op.get("responses") or {}).get("201") or {}
            schema = ((ok.get("content") or {}).get("application/json") or {}).get("schema") \
                or ok.get("schema") or {}
            endpoints.append({
                "method": method.upper(),
                "path": path,
                "summary": str(op.get("summary") or op.get("description") or "")[:200],
                "params": [str(p.get("name")) for p in op.get("parameters") or []
                           if isinstance(p, dict) and p.get("name")][:20],
                "fields": _fields_of(spec, schema),
                "read_only": method.lower() == "get",
            })
    info = spec.get("info") or {}
    return {"openapi": found_at, "title": str(info.get("title") or ""),
            "description": str(info.get("description") or "")[:1000],
            "endpoints": endpoints[:300]}


_READ_TOOL = re.compile(r"^(get|list|search|read|find|query|describe|fetch|lookup|show|count)", re.I)


def _mcp_rpc(url: str, headers: dict, method: str, params: dict) -> dict:
    sent = {"content-type": "application/json", "accept": "application/json, text/event-stream",
            **headers}
    data = mcp_client._post_rpc(url, sent, {"jsonrpc": "2.0", "id": 1, "method": method,
                                           "params": params})
    if "error" in data:
        raise SourceError(str(data["error"].get("message", "MCP 서버 오류")))
    return data.get("result") or {}


def _scan_mcp(url: str, headers: dict) -> dict:
    tools = _mcp_rpc(url, headers, "tools/list", {}).get("tools", [])
    out = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        hint = (t.get("annotations") or {}).get("readOnlyHint")
        name = str(t.get("name") or "")
        out.append({
            "name": name,
            "description": str(t.get("description") or "")[:300],
            "params": list(((t.get("inputSchema") or {}).get("properties") or {}).keys())[:20],
            "read_only": bool(hint) if hint is not None else bool(_READ_TOOL.match(name)),
        })
    return {"tools": out}


# ---------------------------------------------------------------- LLM 정리

PROMPT = """당신은 사내 정보 출처를 스캔한 결과를 정리한다. 아래 사실만 근거로 쓰고, 사실에 없는
주소를 만들지 마라. 출력은 JSON 객체 하나다(설명·코드펜스 없이).

{{
  "summary": "이 출처가 무엇이고 무엇을 조회할 수 있는지 2~4문장",
  "menu": [{{"label": "메뉴 이름", "url": "사실에 있는 주소", "children": [같은 모양]}}],
  "pages": [{{"url": "사실에 있는 주소", "kind": "list|detail|form|dashboard|doc|login|other",
              "info": "이 화면에서 조회할 수 있는 정보", "filters": ["조회 조건"]}}],
  "keywords": ["이 출처의 정보를 대표하는 낱말 5~10개"],
  "stores": {{"유형": {{"mode": "existing|new", "name": "저장소 이름", "reason": "이유 한 문장"}}}}
}}

저장소 추천 규칙: 저장 유형마다 따로 고른다 — 유형이 다르면 맞는 저장소도 다를 수 있다(예: 화면
정리는 업무 시스템 안내 저장소, 내려받은 규정 PDF는 규정 저장소). 기존 저장소 중 주제가 같은 것이
있으면 existing과 그 이름을, 없으면 new와 새 이름(소문자·숫자·하이픈, 40자 이내)을 쓴다.
menu·pages는 웹사이트일 때만 채운다.

출처 종류: {kind}
출처 이름: {name}
기존 저장소: {stores}
저장 유형: {categories}

수집한 사실:
{facts}
"""

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


def _parse(text: str) -> dict:
    cleaned = _FENCE_RE.sub("", (text or "").strip())
    for candidate in (cleaned, cleaned[cleaned.find("{"):cleaned.rfind("}") + 1]):
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    telemetry.signal("json_unreadable")
    return {}


def _facts(kind: str, scan: dict) -> str:
    if kind == "web":
        # 화면이 많으면(메뉴 탐색 100개) 화면마다 덜 싣는다 — 상한(6만 자) 안에 화면이 더 많이 들어가게. 제목·표
        # 머리글·조회 칸은 그대로 두고 본문 발췌·메뉴 링크·접근성 트리를 줄인다(정리에 덜 쓰이는 것부터).
        many = len(scan.get("pages") or []) > 40
        pages = [{
            "url": p["url"], "title": p["title"], "headings": p["headings"][:5 if many else 10],
            "menu_links": [{"url": link["url"], "text": link["text"]}
                           for link in p["links"] if link["nav"]][:10 if many else 40],
            "tables": p["tables"][:5], "fields": p["fields"][:15],
            "requires_login": p["requires_login"], "text": p["text"][:150 if many else 500],
            **({"aria": p["aria"][:600 if many else 2000]} if p.get("aria") else {}),
        } for p in scan.get("pages", [])]
        files = [{"name": f["name"], "link_text": f["text"], "type": f["category"]}
                 for f in scan.get("files") or []]
        facts = {"pages": pages, **({"files": files} if files else {})}
        if scan.get("menu_dom"):
            # 화면에 그려진 메뉴 트리(브라우저 스캔) — 메뉴 구성의 1차 근거다.
            facts = {"menu_tree": scan["menu_dom"], **facts}
        return json.dumps(facts, ensure_ascii=False)[:60000]
    return json.dumps(scan, ensure_ascii=False)[:60000]


def categories_of(scan: dict) -> list[str]:
    """이 스캔에서 저장할 유형 — 조회 정보 정리는 늘, 파일 유형은 받은 것이 있을 때만."""
    present = {f.get("category") for f in scan.get("files") or []}
    return ["pages", *(c for c in CATEGORIES if c != "pages" and c in present)]


def _ask_llm(db: Session, row: InfoSource, scan: dict, stores: list[str]) -> tuple[dict, list[str]]:
    """정리 한 번. 실패해도 스캔은 실패가 아니다 — 이유를 notes에 남기고 결정론 결과로 간다."""
    provider = llm.default_provider(db)
    if provider is None:
        return {}, ["기본 LLM 프로바이더가 없어 정리 없이 수집한 구조만 남겼습니다."]
    text = PROMPT.format(kind=row.kind, name=row.name, stores=", ".join(stores) or "(없음)",
                         categories=", ".join(f"{c}({CATEGORIES[c][0]})" for c in categories_of(scan)),
                         facts=_facts(row.kind, scan))
    images = []
    for p in scan.get("pages", []):
        shot = p.get("shot")
        if shot is None:
            continue
        path = _shot_dir(row.id) / f"{shot}.jpg"
        if path.is_file():
            images.append({"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()}})
    notes: list[str] = []
    attempts = [[{"type": "text", "text": text}, *images]] if images else []
    attempts.append(text)
    for content in attempts:
        try:
            return _parse(llm.chat_completion(provider, [{"role": "user", "content": content}], db)), notes
        except Exception as e:  # noqa: BLE001 — 비전을 못 받는 모델이면 글로만 다시 묻는다
            notes.append(f"LLM 정리 실패{'(캡처 포함)' if content is not text else ''}: {str(e)[:200]}")
    return {}, notes


# ---------------------------------------------------------------- 결과 조립

def _menu_fallback(pages: list[dict]) -> list[dict]:
    """LLM 없이 — 시작 페이지의 메뉴 링크가 1단, 그 페이지에만 있는 메뉴 링크가 2단."""
    if not pages:
        return []
    by_url = {p["url"]: p for p in pages}
    top = [link for link in pages[0]["links"] if link["nav"]][:30]
    top_urls = {link["url"] for link in top}
    menu = []
    for link in top:
        child_page = by_url.get(link["url"])
        children = [] if not child_page else [
            {"label": c["text"] or c["url"], "url": c["url"], "children": []}
            for c in child_page["links"] if c["nav"] and c["url"] not in top_urls
        ][:15]
        menu.append({"label": link["text"] or link["url"], "url": link["url"], "children": children})
    return menu


def _page_kind(p: dict) -> str:
    if p["requires_login"]:
        return "login"
    if p["tables"]:
        return "list"
    if p["fields"]:
        return "form"
    return "doc"


def _clean_menu(items, known: set[str], dropped: list[str], depth: int = 0) -> list[dict]:
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or depth > 3:
            continue
        url = str(item.get("url") or "")
        if url and url not in known:
            dropped.append(url)
            url = ""
        out.append({"label": str(item.get("label") or url or "(이름 없음)")[:80], "url": url,
                    "children": _clean_menu(item.get("children"), known, dropped, depth + 1)})
    return out[:60]


def _menu_urls(items: list[dict]) -> set[str]:
    return {u for m in items for u in ({m["url"]} | _menu_urls(m["children"])) if u}


def _web_result(scan: dict, data: dict) -> tuple[dict, list[str]]:
    pages = scan["pages"]
    crawled = {p["url"] for p in pages}
    dom_menu = scan.get("menu_dom") or []
    linked = crawled | {link["url"] for p in pages for link in p["links"]} | _menu_urls(dom_menu)
    dropped: list[str] = []
    # 브라우저 스캔은 화면에 그려진 메뉴 트리를 그대로 가져온다 — 링크로 짐작한 것보다 낫다.
    menu = _clean_menu(data.get("menu"), linked, dropped) or dom_menu or _menu_fallback(pages)
    by_url = {str(p.get("url")): p for p in data.get("pages") or [] if isinstance(p, dict)}
    dropped += [u for u in by_url if u not in crawled]
    out_pages = []
    for p in pages:
        hint = by_url.get(p["url"], {})
        out_pages.append({
            "url": p["url"], "title": p["title"],
            "kind": str(hint.get("kind") or _page_kind(p)),
            "info": str(hint.get("info") or " · ".join(p["headings"][:5]))[:500],
            "filters": [str(f)[:60] for f in hint.get("filters") or p["fields"]][:15],
            "tables": p["tables"], "headings": p["headings"], "fields": p["fields"],
            "requires_login": p["requires_login"], "text": p["text"], "depth": p.get("depth", 0),
            **({"shot": p["shot"]} if p.get("shot") is not None else {}),
            **{k: p[k] for k in ("path", "start", "frame") if p.get(k)},
        })
    notes = [f"LLM이 낸 주소 중 받지 않은 것을 버렸습니다: {', '.join(sorted(set(dropped))[:5])}"
             ] if dropped else []
    if dropped:
        telemetry.signal("invented_urls")
    if pages and all(p["requires_login"] for p in pages):
        notes.append("모든 페이지가 로그인 화면입니다 — 요청 헤더에 세션 쿠키를 넣고 다시 스캔하세요.")
    return {"menu": menu, "pages": out_pages}, notes


def _keywords(row: InfoSource, scan: dict, data: dict) -> list[str]:
    words = [str(w).strip() for w in data.get("keywords") or [] if str(w).strip()]
    if not words:
        titles = [p.get("title", "") for p in scan.get("pages", [])[:5]]
        titles += [scan.get("title", "")] + [e.get("summary", "") for e in scan.get("endpoints", [])[:5]]
        words = [w for t in titles for w in re.split(r"[\s|·:\-_/]+", t) if len(w) >= 2]
    return list(dict.fromkeys(words))[:10]


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40].strip("-")
    return slug


def _evidence(keywords: list[str], stores: list[storage.Store]) -> list[dict]:
    """기존 저장소마다 키워드가 걸리는 문서 수 — 추천의 근거로 화면에 그대로 보인다."""
    out = []
    for s in stores:
        total, matched = 0, []
        for word in keywords:
            try:
                hits = len(docsearch.search(s.name, word, limit=50)["hits"])
            except Exception:  # noqa: BLE001 — 색인이 아직 없는 저장소
                hits = 0
            if hits:
                matched.append(word)
                total += hits
        out.append({"store": s.name, "hits": total, "keywords": matched, "read_only": s.read_only})
    return sorted(out, key=lambda e: -e["hits"])


def default_folder(name: str) -> str:
    """새 저장소 폴더 제안 — 기존 문서 폴더의 형제 자리, 없으면 내부 저장소 옆."""
    roots = [s.root for s in storage.visible_stores()]
    base = roots[0].parent if roots else Path(get_settings().storage_root or "./data/storage").resolve().parent / "doc-sources"
    return str(base / name)


def _proposal(row: InfoSource, pick: dict, evidence: list[dict], planned: dict[str, str]) -> dict:
    """유형 하나의 저장 위치. planned는 이 제안에서 이미 새로 만들기로 한 저장소 {이름: 폴더} —
    유형 여럿이 같은 새 저장소를 고르면 하나를 함께 쓴다."""
    writable = [e for e in evidence if not e["read_only"]]
    names = {e["store"] for e in writable}
    mode, name = str(pick.get("mode") or ""), str(pick.get("name") or "")
    reason = str(pick.get("reason") or "")[:300]
    if mode == "existing" and name in names:
        return {"mode": "existing", "store": name, "reason": reason or "주제가 같은 저장소입니다.",
                "evidence": evidence}
    best = writable[0] if writable else None
    if not reason and best and best["hits"] >= 5:
        return {"mode": "existing", "store": best["store"], "evidence": evidence,
                "reason": f"키워드가 이 저장소 문서 {best['hits']}건에 걸립니다."}
    candidate = name if mode == "new" and storage._NAME_RE.match(name) else ""
    candidate = candidate or slugify(row.name) or slugify(urlsplit(row.url).hostname or "") or f"source-{row.id}"
    if candidate not in planned:
        taken = {s.name for s in storage.stores()}
        base, n = candidate, 2
        while candidate in taken:
            candidate = f"{base[:37]}-{n}"
            n += 1
        planned.setdefault(candidate, default_folder(candidate))
    return {"mode": "new", "store": candidate, "path": planned[candidate],
            "reason": reason or "주제가 맞는 기존 저장소가 없습니다.", "evidence": evidence}


def _file_words(files: list[dict]) -> list[str]:
    words = [w for f in files for t in (Path(f["name"]).stem, f.get("text") or "")
             for w in re.split(r"[\s|·:\-_/().\[\]]+", t) if len(w) >= 2 and not w.isdigit()]
    return list(dict.fromkeys(words))[:10]


def _targets(row: InfoSource, data: dict, result: dict, visible: list[storage.Store]) -> dict:
    """저장 유형마다 위치를 정한다 — 조회 정보 정리는 출처의 키워드로, 파일 유형은 그 파일들의
    이름·링크 글자로 기존 저장소를 견준다. 파일 유형에 근거가 없으면 정리와 같은 자리로 간다
    (같은 출처의 것은 한곳에 모여 있는 편이 찾기 쉽다).

    지난번에 저장한 유형은 그 자리를 그대로 제안한다 — 다른 곳에 쓰면 같은 파일이 두 벌이 된다."""
    picks = data.get("stores") if isinstance(data.get("stores"), dict) else {}
    planned: dict[str, str] = {}
    writable = {s.name for s in visible if not s.read_only}
    previous = {f["category"]: f["store"] for f in row.saved_files or [] if f["store"] in writable}
    if row.saved_files is None and row.target_store in writable:   # 저장 목록을 남기기 전에 저장한 출처
        previous["pages"] = row.target_store
    out: dict[str, dict] = {}
    for category in categories_of(result):
        files = [f for f in result.get("files") or [] if f["category"] == category]
        pick = picks.get(category) if isinstance(picks.get(category), dict) else {}
        evidence = _evidence(_file_words(files) if files else result["keywords"], visible)
        if category in previous:
            out[category] = {"mode": "existing", "store": previous[category], "evidence": evidence,
                             "reason": "지난번에 저장한 저장소입니다 — 같은 자리에 덮어씁니다."}
            continue
        if category == "pages":
            out[category] = _proposal(row, pick, evidence, planned)
            continue
        best = next((e for e in evidence if not e["read_only"]), None)
        if not pick and not (best and best["hits"] >= 5):
            same = {k: v for k, v in out["pages"].items() if k != "reason"}
            out[category] = {**same, "evidence": evidence,
                             "reason": "따로 맞는 저장소가 없어 조회 정보 정리와 같은 자리에 둡니다."}
            continue
        out[category] = _proposal(row, pick, evidence, planned)
    return out


def scan(db: Session, row: InfoSource) -> None:
    """스캔 한 번 — 결과·제안을 행에 쓴다. 작업 큐에서 돈다(start_scan)."""
    headers = _headers(row)
    notes: list[str] = []

    def step(text: str) -> None:
        progress_step(row.id, text)

    if row.kind == "web":
        result = _crawl(row.url, headers, known_urls(db, row, "server"), step)
        got, missed = _download(result.pop("downloads"), headers, result["origin"], step=step)
        result["skipped"] = (result["skipped"] + missed)[:80]
        if not result["pages"]:
            raise SourceError("받은 페이지가 없습니다: "
                              + "; ".join(f"{s['url']} — {s['reason']}" for s in result["skipped"][:3]))
        captures = []
        pages_md, md_notes = _server_pages(row)
        notes += md_notes
        if browser_available():
            try:
                targets = [result["pages"][0]["url"]] + [
                    link["url"] for link in result["pages"][0]["links"] if link["nav"]
                    and _origin(link["url"]) == result["origin"]
                    and not _DANGEROUS_LINK.search(f"{link['url']} {link['text']}")]
                step("브라우저로 화면을 그려 캡처하는 중")
                actor = _Actor(db, row.id, pages_md, notes)
                rendered = _browse(row.id, list(dict.fromkeys(targets)), headers, result["origin"], list(pages_md),
                                   prepare=actor)
                actor.save()
                if rendered["browser"] != "chromium":
                    notes.append(f"내장 브라우저가 없어 서버에 설치된 {rendered['browser']}로 그렸습니다"
                                 "(python -m playwright install --only-shell chromium으로 받을 수 있습니다).")
                if rendered["trace"]:
                    notes.append("열지 못한 화면이 있어 실패 기록(trace)을 남겼습니다 — 스캔 결과에서 받아 "
                                 "python -m playwright show-trace로 열면 단계마다 화면·요청이 보입니다.")
                result["trace"] = rendered["trace"]
                by_url = {p["url"]: p for p in result["pages"]}
                for r in rendered["pages"]:
                    if r.get("error"):
                        notes.append(f"브라우저로 열지 못함: {r['url']} — {r['error']}")
                        continue
                    html = r.pop("html")
                    if "shot" not in r:   # 「페이지」로 받으려고 (조건을 채워) 그린 화면
                        if r["url"] in pages_md and (cap := _server_capture(pages_md[r["url"]], r["url"], html)):
                            captures.append(cap)
                        continue
                    seen_page = _read_page(r["url"], html)
                    page = by_url.get(r["url"])
                    if page is None:
                        seen_page["depth"] = 1
                        result["pages"].append(seen_page)
                        page = seen_page
                    elif len(seen_page["links"]) > len(page["links"]):
                        # 스크립트가 그리는 메뉴(SPA) — 렌더링한 쪽이 더 많이 안다.
                        page.update({k: seen_page[k] for k in ("links", "headings", "tables", "fields")})
                    page["shot"], page["aria"] = r["shot"], r["aria"]
                result["browser"] = True
            except Exception as e:  # noqa: BLE001 — 브라우저가 없어도 HTTP 결과는 쓴다
                notes.append(f"브라우저 스캔을 건너뛰었습니다: {str(e)[:200]}")
                result["browser"] = False
        else:
            result["browser"] = False
        if pages_md and not result["browser"]:
            notes.append("브라우저를 쓰지 못해 「페이지」로 받는 화면을 받지 못했습니다.")
        captured, capture_notes = _capture_files(captures)
        result["files"], stage_notes = _stage(row.id, captured + got)
        notes += capture_notes + stage_notes
    elif row.kind == "api":
        step("OpenAPI 문서를 찾는 중")
        result = _scan_api(row.url, headers)
        if not result["endpoints"] and result.get("sample_shape") is None:
            raise SourceError("OpenAPI 문서도, JSON 응답도 찾지 못했습니다.")
    else:
        step("도구 목록을 읽는 중")
        result = _scan_mcp(row.url, headers)
    _finish(db, row, result, notes)


# ---------------------------------------------------------------- 스캔 이력

def known_urls(db: Session, row: InfoSource, via: str) -> dict:
    """같은 방법(server·browser)으로 한 지난 스캔의 주소별 결과 — {url: {kind, status, sha, depth}}.

    방법끼리는 섞지 않는다: 브라우저 스캔은 로그인한 화면을 보고 서버는 못 본다 — 섞으면 서버가
    못 여는 화면을 범위에 넣고, 방법을 바꿀 때마다 전부 "새로"·"없어짐"으로 보인다.
    """
    last = db.execute(
        select(InfoSourceScan).where(InfoSourceScan.source_id == row.id, InfoSourceScan.via == via,
                                     InfoSourceScan.status == "done")
        .order_by(InfoSourceScan.id.desc()).limit(1)
    ).scalar_one_or_none()
    return dict(last.urls or {}) if last else {}


def _page_sha(p: dict) -> str:
    # 화면이 바뀌었는지는 저장되는 내용으로 본다(정리 문구는 LLM이 매번 조금씩 달리 쓴다).
    keys = ("title", "headings", "tables", "fields", "text")
    return hashlib.sha256(json.dumps([p.get(k) for k in keys], ensure_ascii=False).encode()).hexdigest()


def _compare(result: dict, before: dict) -> tuple[dict, dict]:
    """이번 결과에 바뀜 표시(new·changed·same)를 달고, 이력에 남길 주소표와 집계를 만든다."""
    urls: dict[str, dict] = {}
    counts = {"new": 0, "changed": 0, "same": 0, "gone": 0}
    for kind, items in (("page", result.get("pages") or []), ("file", result.get("files") or [])):
        for item in items:
            sha = item.get("sha") or _page_sha(item)
            prev = before.get(item["url"], {})
            if prev.get("kind") != kind or prev.get("status") != "ok":
                change = "new"
            else:
                change = "same" if prev.get("sha") == sha else "changed"
            item["change"] = change
            counts[change] += 1
            urls[item["url"]] = {"kind": kind, "status": "ok", "sha": sha,
                                 **({"depth": item.get("depth", 0)} if kind == "page" else {})}
    for s in result.get("skipped") or []:
        urls.setdefault(s["url"], {"kind": "skip", "status": s.get("status") or s["reason"][:40]})
    gone = [u for u, k in before.items() if k.get("status") == "ok" and u not in urls]
    counts["gone"] = len(gone)
    result["gone"] = gone[:50]
    return urls, counts


def _record(db: Session, row: InfoSource, *, via: str, started, status: str, urls=None,
            counts=None, pages: int = 0, files: int = 0, error: str | None = None) -> None:
    db.add(InfoSourceScan(source_id=row.id, via=via, status=status, started_at=started,
                          finished_at=datetime.now(timezone.utc), pages=pages, files=files,
                          changes=counts, urls=urls, error=error))
    db.flush()
    old = db.execute(
        select(InfoSourceScan).where(InfoSourceScan.source_id == row.id)
        .order_by(InfoSourceScan.id.desc()).offset(MAX_HISTORY)
    ).scalars().all()
    for o in old:
        db.delete(o)


def history(db: Session, row: InfoSource) -> list[dict]:
    rows = db.execute(
        select(InfoSourceScan).where(InfoSourceScan.source_id == row.id)
        .order_by(InfoSourceScan.id.desc())
    ).scalars().all()
    return [{"id": r.id, "via": r.via, "status": r.status, "started_at": r.started_at,
             "finished_at": r.finished_at, "pages": r.pages, "files": r.files,
             "changes": r.changes, "error": r.error} for r in rows]


def _finish(db: Session, row: InfoSource, result: dict, notes: list[str]) -> None:
    """수집한 것을 정리·제안해 행에 쓴다 — 서버 스캔과 브라우저 스캔이 같은 길로 끝난다."""
    started = row.scanned_at   # 스캔 중에는 시작 시각이다(start_scan)
    visible = storage.visible_stores()
    progress_step(row.id, "LLM이 메뉴·화면을 정리하고 저장 위치를 고르는 중")
    data, llm_notes = _ask_llm(db, row, result, [s.name for s in visible])
    notes += llm_notes
    if row.kind == "web":
        shaped, web_notes = _web_result(result, data)
        result.update(shaped)
        notes += web_notes
    via = result.get("via") or "server"
    before = known_urls(db, row, via)
    urls, counts = _compare(result, before)
    if before:
        notes.append(f"지난 스캔과 비교 — 새로 {counts['new']} · 바뀜 {counts['changed']} · "
                     f"그대로 {counts['same']} · 없어짐 {counts['gone']}")
    result["summary"] = str(data.get("summary") or "")[:2000]
    result["keywords"] = _keywords(row, result, data)
    result["notes"] = notes
    row.scan = result
    row.proposal = {"targets": _targets(row, data, result, visible)}
    row.status, row.error = "scanned", None
    row.scanned_at = datetime.now(timezone.utc)
    _record(db, row, via=via, started=started, status="done", urls=urls,
            counts=counts, pages=len(result.get("pages") or []), files=len(result.get("files") or []))
    db.commit()
    from . import coverage  # noqa: PLC0415 — 하네스: 출처의 발견과 저장소의 유형을 다시 견준다(coverage.run_round)

    coverage.after_scan(db, row, f"스캔 · {via}")


def _fail(db: Session, source_id: int, error: Exception, via: str) -> None:
    db.rollback()
    row = db.get(InfoSource, source_id)
    started = row.scanned_at
    row.status, row.error = "failed", str(error)[:2000]
    _record(db, row, via=via, started=started, status="failed", error=row.error)
    db.commit()


def _submit(source_id: int) -> None:
    """테스트에서 인라인으로 바꾸는 큐 경계."""
    jobs.submit(_scan_job, source_id)


def _scan_job(source_id: int) -> None:
    from ..db import SessionLocal  # noqa: PLC0415

    with SessionLocal() as session:
        row = session.get(InfoSource, source_id)
        if row is None:
            return
        try:
            scan(session, row)
        except Exception as e:  # noqa: BLE001 — 실패 이유는 화면에 그대로 보인다
            _fail(session, source_id, e, "server")
        finally:
            progress_end(source_id)


# 스캔하는 동안의 진행 기록 — 출처마다(프로세스 안). 화면이 짧은 간격으로 읽어 실시간으로 보인다.
# DB에 쓰지 않는다: 화면 하나 받을 때마다 쓰면 스캔 하나에 수십 번 쓰게 된다. 끝난 결과는 scan에 남고,
# 다음 스캔이 시작될 때까지는 지난 기록을 그대로 둔다(늦게 온 조회도 끝을 본다).
_PROGRESS: dict[int, dict] = {}
_PROGRESS_LOCK = threading.Lock()
MAX_STEPS = 200


def progress_start(source_id: int, text: str) -> None:
    with _PROGRESS_LOCK:
        _PROGRESS[source_id] = {"running": True, "steps": []}
    progress_step(source_id, text)


def progress_step(source_id: int, text: str) -> None:
    with _PROGRESS_LOCK:
        state = _PROGRESS.get(source_id)
        if state is not None:
            state["steps"] = (state["steps"] + [{"at": datetime.now(timezone.utc).isoformat(),
                                                 "text": text[:300]}])[-MAX_STEPS:]


def progress_end(source_id: int) -> None:
    with _PROGRESS_LOCK:
        if source_id in _PROGRESS:
            _PROGRESS[source_id]["running"] = False


def progress(source_id: int, after: int = 0) -> dict:
    """after를 주면 그 뒤의 기록만 — 화면이 이어 받는다(total은 지금까지 쌓인 수)."""
    with _PROGRESS_LOCK:
        state = _PROGRESS.get(source_id) or {"running": False, "steps": []}
        return {"running": state["running"], "total": len(state["steps"]),
                "steps": state["steps"][after:]}


def _refuse_if_running(row: InfoSource) -> None:
    if row.status == "scanning" and row.scanned_at:
        started = row.scanned_at if row.scanned_at.tzinfo else row.scanned_at.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - started).total_seconds() < STALE_SCAN_SECONDS:
            raise ScanBusy("이미 스캔 중입니다.")


def start_scan(db: Session, row: InfoSource) -> None:
    _refuse_if_running(row)
    row.status, row.error = "scanning", None
    row.scanned_at = datetime.now(timezone.utc)   # 스캔 중에는 시작 시각이다
    db.commit()
    progress_start(row.id, "스캔을 시작합니다")
    _submit(row.id)


def start_bot(db: Session, row: InfoSource) -> None:
    """서버 봇 — 수집 조건 전부를 서버 브라우저에서 북마크와 같은 엔진으로 돈다(services/sourcebot). 결과는 북마크의
    봇 실행과 같다(화면 목록은 지난 스캔 그대로, 받은 파일·수집 결과가 바뀐다). 저장은 사람이 한다."""
    if row.kind != "web" or not row.scan:
        raise SourceError("서버 봇은 한 번 스캔한 웹사이트 출처에서 돕니다.")
    if not query_screens(row):
        raise SourceError("수집 조건이 없습니다 — 봇이 돌 화면을 먼저 정하세요.")
    _refuse_if_running(row)
    row.status, row.error = "scanning", None
    row.scanned_at = datetime.now(timezone.utc)
    db.commit()
    progress_start(row.id, "서버 봇 — 수집 조건대로 서버 브라우저에서 받습니다")
    _submit_bot(row.id)


def _submit_bot(source_id: int) -> None:
    """테스트에서 인라인으로 바꾸는 큐 경계(서버 봇)."""
    jobs.submit(_bot_job, source_id)


def _run_bot(db: Session, row: InfoSource) -> None:
    from . import skills, sourcebot  # noqa: PLC0415

    payload = skills.bot(row, served_screens(row), timeout=sourcebot.DEFAULT_TIMEOUT,
                         step=lambda t: progress_step(row.id, t))
    result = _browser_result(row, payload)
    _finish(db, row, result, ["서버 봇으로 받은 결과입니다(서버 브라우저 · 맡긴 세션 · 수집 조건대로).",
                              *result.pop("stage_notes", [])])


def _bot_job(source_id: int) -> None:
    from ..db import SessionLocal  # noqa: PLC0415

    with SessionLocal() as session:
        row = session.get(InfoSource, source_id)
        if row is None:
            return
        try:
            _run_bot(session, row)
        except Exception as e:  # noqa: BLE001 — 실패 이유는 화면에 그대로 보인다
            _fail(session, source_id, e, "browser")
        finally:
            progress_end(source_id)


# ---------------------------------------------------------------- 브라우저 스캔(북마크릿)
#
# SSO(EP·SiteMinder) 뒤의 사이트는 서버가 로그인할 수 없다(다중 인증). 사용자가 로그인한 탭에서
# 북마크릿이 화면을 읽어 **JSON 파일로 내려받고**, 그 파일을 콘솔이 올린다. 세션은 브라우저
# 밖으로 나가지 않는다. 파일로 오가는 이유: 운영 콘솔은 http라 https 페이지가 직접 부를 수 없다
# (혼합 콘텐츠). 올라온 것은 **남이 만든 입력**으로 다룬다 — 출처가 같은지 보고, 모양·길이를 자른다.

BROWSER_AGENT = "gpax-scan/1"
# 북마크릿이 받은 파일까지 싣는다(scanAgent.js: 파일 60개, 하나 10MB, 합 50MB) — base64로 4/3배가 된다.
# 파일 수는 수집(조회 결과 파일 + 행마다 상세의 첨부, 화면마다 20행)이 채운다.
MAX_UPLOAD_BYTES = 80_000_000
MAX_BROWSER_FILES = 60
# 브라우저 결과의 화면 — 열린 화면 + 메뉴의 GET 화면(scanAgent.js MAX_FETCH 25) + 메뉴 탐색(MAX_EXPLORE 100). 서버 스캔의
# 쪽수(MAX_PAGES)와 따로 둔다: 예전에는 그 두 배(60)에서 잘라, 탐색이 찾은 뒤쪽 화면이 말없이 버려졌다.
MAX_BROWSER_PAGES = 150


def _s(value, cap: int) -> str:
    return str(value or "").strip()[:cap]


def _strs(values, count: int, cap: int) -> list[str]:
    return [_s(v, cap) for v in (values if isinstance(values, list) else [])[:count] if _s(v, cap)]


def _same(url, origin: str) -> str:
    url = _s(url, 1024)
    return url if url and _origin(url) == origin else ""


def _menu_in(items, origin: str, budget: list[int], depth: int = 0) -> list[dict]:
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or depth > 4 or budget[0] <= 0:
            continue
        budget[0] -= 1
        label = _s(item.get("label"), 80)
        children = _menu_in(item.get("children"), origin, budget, depth + 1)
        if label or children:
            out.append({"label": label or "(이름 없음)", "url": _same(item.get("url"), origin),
                        "children": children})
    return out


def _check_payload(row: InfoSource, payload, agent: str, what: str) -> str:
    """북마크가 만든 파일인지 — 이 출처의 북마크·이 사이트에서 만든 것만. 출처(origin)를 돌려준다."""
    if row.kind != "web":
        raise SourceError("브라우저 스캔은 웹사이트 출처에만 씁니다.")
    if not isinstance(payload, dict) or payload.get("agent") != agent:
        raise SourceError(f"{what} 파일이 아닙니다(콘솔의 북마크릿으로 만든 파일을 올리세요).")
    # 북마크는 출처마다 하나다 — 같은 사이트에 출처가 여럿이어도 다른 출처의 파일은 받지 않는다.
    source = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    if source.get("id") != row.id:
        raise SourceError(f"다른 출처의 북마크로 만든 파일입니다: {_s(source.get('name'), 64) or '알 수 없음'} "
                          f"(이 출처는 {row.name}) — 이 화면의 북마크로 다시 하세요.")
    origin = _origin(row.url)
    if _origin(_s(payload.get("origin"), 300)) != origin:
        raise SourceError(f"다른 사이트에서 만든 파일입니다: {_s(payload.get('origin'), 100)} "
                          f"(이 출처는 {origin})")
    return origin


# 화면으로 가는 길(녹화·메뉴 탐색) — 누른 요소의 특징과 그 요소가 있던 틀의 경로(scanAgent.js 「위치 찾기」).
# 북마크가 다시 밟는 것이라 모양·길이만 자르고, 주소는 같은 출처의 경로만 둔다.
MAX_PATH_STEPS = 20
_LOC_KEYS = {"tag": 16, "text": 120, "id": 120, "name": 120, "title": 120, "code": 200, "href": 300,
             "cls": 120, "xpath": 300, "role": 40, "aria": 120}


def _loc_in(d) -> dict | None:
    if not isinstance(d, dict):
        return None
    loc = {k: _s(d.get(k), cap) for k, cap in _LOC_KEYS.items() if _s(d.get(k), cap)}
    if not loc.get("href", "/").startswith("/"):
        loc.pop("href")
    return loc if re.fullmatch(r"[a-z][a-z0-9]{0,15}", loc.get("tag", "")) and len(loc) > 1 else None


def _frames_in(items) -> list[dict]:
    out = []
    for f in (items if isinstance(items, list) else [])[:4]:
        if not isinstance(f, dict):
            return []
        src = _s(f.get("src"), 300)
        index = f.get("index")
        out.append({"id": _s(f.get("id"), 120), "name": _s(f.get("name"), 120),
                    "src": src if src.startswith("/") else "",
                    "index": index if isinstance(index, int) and 0 <= index < 100 else -1})
    return out


def _route_in(s: dict, origin: str) -> dict:
    """화면으로 가는 길(path·start·frame)과 녹화가 보여 준 버튼(search·export)·상세 칸(detail)."""
    out: dict = {}
    steps = []
    for st in (s.get("path") if isinstance(s.get("path"), list) else [])[:MAX_PATH_STEPS]:
        target = _loc_in(st.get("target")) if isinstance(st, dict) else None
        if target is None:   # 길 하나가 깨지면 그 길은 밟을 수 없다
            steps = []
            break
        steps.append({"frame": _frames_in(st.get("frame")), "target": target})
    start = _same(s.get("start"), origin)
    if steps and start:
        out.update(path=steps, start=start)
    if s.get("frame"):
        out["frame"] = _frames_in(s.get("frame"))
    for key in ("search", "export"):
        loc = _loc_in(s.get(key))
        if loc:
            out[key] = loc
    d = s.get("detail")
    if (isinstance(d, dict) and isinstance(d.get("col"), int) and 0 <= d["col"] < 50
            and re.fullmatch(r"[a-z][a-z0-9]{0,15}", str(d.get("tag") or ""))):
        out["detail"] = {"col": d["col"], "tag": d["tag"]}
    return out


def _replay_pages(row: InfoSource) -> list[dict]:
    """봇 실행은 화면을 다시 읽지 않는다 — 지난 스캔의 화면을 북마크가 읽은 것과 같은 모양으로 넘긴다
    (메뉴 탐색이 찾은 길·조건을 고를 화면이 그대로 남는다)."""
    return [{"url": p["url"], "title": p.get("title") or "", "headings": p.get("headings") or [],
             "tables": p.get("tables") or [], "fields": p.get("fields") or [],
             "requires_login": bool(p.get("requires_login")), "links": [], "text": p.get("text") or "",
             "depth": p.get("depth", 0), **{k: p[k] for k in ("path", "start", "frame") if p.get(k)}}
            for p in (row.scan or {}).get("pages") or [] if p.get("url")]


def from_browser(row: InfoSource, payload) -> dict:
    """북마크릿 결과 → _crawl과 같은 모양. 다른 사이트의 결과·모르는 파일은 받지 않는다.
    봇 실행(replay)은 수집 결과·파일만 싣는다 — 화면·메뉴는 지난 스캔 것을 쓴다."""
    origin = _check_payload(row, payload, BROWSER_AGENT, "브라우저 스캔 결과")
    if payload.get("replay") is True:
        pages = _replay_pages(row)
        if not pages:
            raise SourceError("봇 실행은 스캔한 뒤에 할 수 있습니다 — 먼저 스캔·수집을 하세요.")
        downloads, skipped = _browser_files(payload.get("files"), origin)
        return {"origin": origin, "pages": pages, "skipped": skipped, "sitemap": 0, "browser": False,
                "via": "browser", "menu_dom": (row.scan or {}).get("menu") or [], "replay": True,
                "downloads": downloads, "collected": _collected_in(payload.get("collected"), origin),
                "datasets": _datasets_in(payload.get("datasets"), origin),
                "captures": _captures_in(payload.get("captures"), origin, query_screens(row)),
                "queries_version": _s(payload.get("queries_version"), 32)}
    pages, seen = [], set()
    for p in (payload.get("pages") if isinstance(payload.get("pages"), list) else [])[:MAX_BROWSER_PAGES]:
        url = _same(p.get("url"), origin) if isinstance(p, dict) else ""
        if not url or url in seen:
            continue
        seen.add(url)
        links = [{"url": u, "text": _s(link.get("text"), 120), "nav": bool(link.get("nav"))}
                 for link in (p.get("links") if isinstance(p.get("links"), list) else [])[:200]
                 if isinstance(link, dict) and (u := _same(link.get("url"), origin))]
        tables = p.get("tables") if isinstance(p.get("tables"), list) else []
        pages.append({
            "url": url, "title": _s(p.get("title"), 200), "headings": _strs(p.get("headings"), 30, 200),
            "tables": [t for t in (_strs(t, 40, 80) for t in tables[:10]) if t],
            "fields": _strs(p.get("fields"), 30, 80), "requires_login": bool(p.get("requires_login")),
            "links": links, "text": _s(p.get("text"), TEXT_CAP), "depth": 0,
            # 메뉴 탐색이 찾은 화면 — 주소로는 열리지 않아 누른 메뉴(길)로 간다
            **{k: v for k, v in _route_in(p, origin).items() if k in ("path", "start", "frame")},
        })
    if not pages:
        raise SourceError("파일에 이 출처의 화면이 없습니다.")
    downloads, skipped = _browser_files(payload.get("files"), origin)
    return {"origin": origin, "pages": pages, "skipped": skipped, "sitemap": 0, "browser": False,
            "via": "browser", "menu_dom": _menu_in(payload.get("menu"), origin, [400]),
            "downloads": downloads, "collected": _collected_in(payload.get("collected"), origin),
            "datasets": _datasets_in(payload.get("datasets"), origin),
            "captures": _captures_in(payload.get("captures"), origin, query_screens(row)),
            "queries_version": _s(payload.get("queries_version"), 32)}


def _collected_in(items, origin: str) -> list[dict]:
    """수집 결과(화면마다 결과 행·연 상세·받은 파일 수, 막힌 까닭) — 스캔 메모로 보인다."""
    out = []
    for c in (items if isinstance(items, list) else [])[:MAX_QUERY_SCREENS]:
        if not isinstance(c, dict):
            continue
        counts = {k: c[k] if isinstance(c.get(k), int) and c[k] >= 0 else 0
                  for k in ("rows", "details", "files", "pages")}
        via = c.get("via") if c.get("via") in ("open", "path", "url") else ""
        repair, data = _repair_in(c.get("repair")), _data_in(c.get("data"))
        out.append({"screen": _s(c.get("screen"), 200), "url": _same(c.get("url"), origin),
                    **counts, "notes": _strs(c.get("notes"), 10, 200), "via": via,
                    "collect": "page" if c.get("collect") == "page" else "files",
                    **({"repair": repair} if repair else {}), **({"data": data} if data else {})})
    return out


_ENDS = ("total", "short", "empty", "one", "repeat", "cap", "error", "stop")


def _data_in(d) -> dict | None:
    """목록을 조회 응답으로 받은 보고 — 몇 건을 받았고 전체가 몇 건이며 어디서 멈췄나, 그리고 그 요청의 모양
    (경로·인자 이름 — 값은 없다). 수집 방법 분석(LLM)이 읽는다."""
    if not isinstance(d, dict) or d.get("via") != "api":
        return None
    api = d.get("api") if isinstance(d.get("api"), dict) else {}
    total = d.get("total")
    return {"via": "api", "got": d["got"] if isinstance(d.get("got"), int) and d["got"] >= 0 else 0,
            "total": total if isinstance(total, int) and not isinstance(total, bool) and total >= 0 else None,
            "complete": d.get("complete") is True, "end": d.get("end") if d.get("end") in _ENDS else "",
            "key": _s(d.get("key"), 120), "since": _date_in(d.get("since")),
            "api": {"method": _s(api.get("method"), 8).upper(), "path": _s(api.get("path"), 300),
                    "list": _s(api.get("list"), 120), "page": _s(api.get("page"), 120),
                    "size": _s(api.get("size"), 120), "params": _strs(api.get("params"), 40, 120)}}


def _date_in(v) -> str:
    v = _s(v, 10)
    return v if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) else ""


def _repair_in(r) -> dict | None:
    """막힌 곳의 보고 — 못 찾은 단계와 그 자리에 실제로 있던 요소들, 또는 못 찾은 조건 칸과 있던 칸들."""
    if not isinstance(r, dict):
        return None
    if r.get("kind") == "step" and isinstance(r.get("step"), int) and 0 <= r["step"] < MAX_PATH_STEPS:
        target = _loc_in(r.get("target"))
        raw = r.get("candidates") if isinstance(r.get("candidates"), list) else []
        if target:
            return {"kind": "step", "step": r["step"], "target": target, "frame": _frames_in(r.get("frame")),
                    "candidates": [c for c in (_loc_in(x) for x in raw[:MAX_CANDIDATES]) if c]}
    if r.get("kind") == "fields":
        missing, seen = _strs(r.get("missing"), MAX_CONDITIONS, 80), _strs(r.get("seen"), 40, 80)
        if missing:
            return {"kind": "fields", "missing": missing, "seen": seen}
    return None


def _collected_notes(collected: list[dict]) -> list[str]:
    notes = []
    for c in collected:
        d = c.get("data")
        rows = (f"목록 {d['got']}건" + (f"/전체 {d['total']}건" if d["total"] is not None else "") +
                (" 빠짐없음" if d["complete"] else f" 덜 받음({d['end']})") + f", 첫 쪽 {c['rows']}행"
                if d else f"결과 {c['rows']}행")
        got = f"페이지 {c.get('pages', 0)}장" if c.get("collect") == "page" else f"파일 {c['files']}개"
        line = f"수집 · {c['screen'] or c['url']}: {rows} 중 상세 {c['details']}건, {got}"
        notes.append(line + (f" — {' / '.join(c['notes'][:3])}" if c["notes"] else ""))
    return notes


MAX_CAPTURES = 200            # 한 번에 담는 조회 결과 페이지(scanAgent.js MAX_PAGES와 같다)
MAX_CAPTURE_CHARS = 100_000
MAX_CAPTURE_HTML = 500_000
_HTML_DROP = re.compile(r"<(script|iframe|frame|object|embed|noscript)\b.*?(</\1\s*>|$)", re.I | re.S)
_HTML_ON = re.compile(r"""\son[a-z]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", re.I)
_HTML_JS = re.compile(r"""(href|src|action)\s*=\s*(["']?)\s*javascript:""", re.I)
_NO_SCRIPT = '<meta http-equiv="Content-Security-Policy" content="script-src \'none\'; object-src \'none\'">'


def _captures_in(items, origin: str, screens: list[dict]) -> list[dict]:
    """북마크가 담은 조회 결과 페이지 — 「페이지」로 받기로 한 화면의 것만. 원본 HTML은 그 화면이 HTML도 받기로
    했을 때만 싣는다. 길이를 자른다."""
    kinds = {s["url"]: s.get("page_format") or "md" for s in screens if s.get("collect") == "page"}
    out = []
    for c in (items if isinstance(items, list) else [])[:MAX_CAPTURES]:
        url = _same(c.get("url"), origin) if isinstance(c, dict) else ""
        if url not in kinds:
            continue
        markdown = c.get("markdown") if isinstance(c.get("markdown"), str) else ""
        if not markdown.strip():
            continue
        html = c.get("html") if kinds[url] == "md_html" and isinstance(c.get("html"), str) else ""
        out.append({"screen": _s(c.get("screen"), 200) or url, "url": url,
                    "kind": "detail" if c.get("kind") == "detail" else "list",
                    "label": _s(c.get("label"), 200), "title": _s(c.get("title"), 200),
                    "markdown": markdown[:MAX_CAPTURE_CHARS], "html": html[:MAX_CAPTURE_HTML]})
    return out


def _safe_html(html: str) -> str:
    """원본 HTML을 저장해도 열었을 때 스크립트가 돌지 않게 — 스크립트·틀을 빼고, 맨 앞에 스크립트 금지 정책."""
    html = _HTML_JS.sub(r"\1=\2#", _HTML_ON.sub("", _HTML_DROP.sub("", html)))
    return _NO_SCRIPT + "\n" + html


def _capture_files(captures: list[dict]) -> tuple[list[dict], list[str]]:
    """조회 결과 페이지 → 저장할 파일(_stage가 받는 모양). 마크다운은 색인·온톨로지가 읽고, 원본 HTML은 점 폴더
    (.html)에 둔다 — 색인은 HTML을 평문으로 읽어 태그가 검색에 섞이므로 점 폴더(색인 제외)로 뺀다."""
    out, count = [], {}
    for c in captures:
        page = c["url"].split("#")[0]
        name = _folder_name(f"{_folder_name(c['screen'])[:50]} - {c['label'] or c['kind']}")[:100]
        head = [f"# {c['label'] or c['title'] or c['screen']}", "",
                f"- 조회 화면: {c['screen']}", f"- 주소: {page}",
                f"- 종류: {'상세' if c['kind'] == 'detail' else '결과 목록'}", ""]
        url = f"{page}#{quote(c['screen'] + ' / ' + (c['label'] or c['kind']))}"
        out.append({"url": url, "name": f"{name}.md", "text": c["label"], "page": page, "ext": ".md",
                    "category": "captures", "data": ("\n".join(head) + "\n" + c["markdown"] + "\n").encode("utf-8")})
        if c["html"]:
            out.append({"url": url + "#html", "name": f".html/{name}.html", "text": c["label"], "page": page,
                        "ext": ".html", "category": "captures", "data": _safe_html(c["html"]).encode("utf-8")})
        count[c["screen"]] = count.get(c["screen"], 0) + 1
    return out, [f"페이지 · {screen}: {n}장을 담았습니다" for screen, n in count.items()]


def _browser_files(items, origin: str) -> tuple[list[dict], list[dict]]:
    """북마크릿이 받아 실은 파일 — 같은 출처의 주소, 받는 형식, 크기 상한만 받는다."""
    downloads, skipped, seen = [], [], set()
    for f in (items if isinstance(items, list) else [])[:MAX_BROWSER_FILES]:
        if not isinstance(f, dict):
            continue
        url = _same(f.get("url"), origin)
        if not url or url in seen:
            continue
        seen.add(url)
        given = _s(f.get("name"), 200)
        ext = _file_ext(url, _s(f.get("type"), 200)) or (
            Path(given).suffix.lower() if Path(given).suffix.lower() in FILE_TYPES else "")
        try:
            body = base64.b64decode(_s(f.get("data"), MAX_FILE_BYTES * 2), validate=True)
        except (binascii.Error, ValueError):
            skipped.append({"url": url, "reason": "파일 내용이 깨져 있음"})
            continue
        if not ext:
            skipped.append({"url": url, "reason": "받지 않는 형식"})
            continue
        name = (_folder_name(Path(given).stem)[:80] + ext if Path(given).suffix.lower() == ext
                else _file_name(url, _s(f.get("text"), 120), ext))
        downloads.append({"url": url, "name": name, "text": _s(f.get("text"), 120),
                          "page": _same(f.get("page"), origin), "body": body, "ctype": "", "ext": ext})
    return downloads, skipped


# ---------------------------------------------------------------- 목록 누적(전체 + 증분)
#
# 북마크가 조회 응답에서 받은 목록(레코드)은 화면마다 **누적**한다. 처음에는 전체를 받고, 다음부터는 지난번에
# 빠짐없이 받은 날(@last)부터 받아 키로 합친다(같은 키는 새 값으로). 누적본은 받아 둔 파일 자리(_file_dir — 스캔
# 마다 비운다) 밖에 두고, 스캔마다 누적 전체를 CSV 한 장으로 만들어 다른 내려받은 파일과 같은 길(표 유형)로
# 저장한다. 사이트에서 지워진 행은 지우지 않는다 — 증분 조회로는 지워진 것을 알 수 없다.

MAX_DATASET_ROWS = 20_000    # 한 번에 받는 레코드(scanAgent.js MAX_RECORDS와 같다)
MAX_DATASET_COLS = 200
MAX_VALUE = 2000


def _dataset_dir(source_id: int) -> Path:
    root = Path(get_settings().storage_root or "./data/storage").resolve()
    return root / ".infosource" / "datasets" / str(source_id)


_DROP = object()


def _value_in(v):
    """값 하나 — 글자·숫자·참거짓·빈 값만. 객체·배열은 버린다(_DROP)."""
    if v is None or isinstance(v, bool) or isinstance(v, int):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    return _s(v, MAX_VALUE) if isinstance(v, str) else _DROP


def _datasets_in(items, origin: str) -> list[dict]:
    """북마크가 받은 목록 — 같은 출처의 화면만, 값은 글자·숫자만(길이를 자른다)."""
    out = []
    for d in (items if isinstance(items, list) else [])[:MAX_QUERY_SCREENS]:
        url = _same(d.get("url"), origin) if isinstance(d, dict) else ""
        if not url:
            continue
        columns = [{"key": _s(c.get("key"), 120), "label": _s(c.get("label"), 80)}
                   for c in (d.get("columns") if isinstance(d.get("columns"), list) else [])[:MAX_DATASET_COLS]
                   if isinstance(c, dict) and _s(c.get("key"), 120)]
        records = []
        for r in (d.get("records") if isinstance(d.get("records"), list) else [])[:MAX_DATASET_ROWS]:
            if isinstance(r, dict):
                rec = {_s(k, 120): _value_in(v) for k, v in list(r.items())[:MAX_DATASET_COLS]
                       if isinstance(k, str) and _s(k, 120)}
                records.append({k: v for k, v in rec.items() if v is not _DROP})
        key, total = _s(d.get("key"), 120), d.get("total")
        out.append({"screen": _s(d.get("screen"), 200) or url, "url": url,
                    "key": key if key in {c["key"] for c in columns} else "",
                    "columns": columns, "records": records,
                    "total": total if isinstance(total, int) and not isinstance(total, bool) and total >= 0 else None,
                    "complete": d.get("complete") is True, "since": _date_in(d.get("since"))})
    return out


def _record_key(key: str, rec: dict) -> str:
    v = rec.get(key) if key else None
    if v not in (None, ""):
        return f"k:{v}"
    return "h:" + hashlib.sha256(json.dumps(rec, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]


SEEN_COLUMNS = ("수집 처음", "수집 바뀜")   # 목록 CSV 끝의 두 열 — 그 건의 관측 시점(내용 온톨로지가 읽는다)


def _dataset_csv(columns: list[dict], records: list[dict], dates: list[list[str]] | None = None) -> bytes:
    keys = [c["key"] for c in columns]
    for r in records:
        keys += [k for k in r if k not in keys]
    label = {c["key"]: c["label"] for c in columns if c["label"]}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([label.get(k) or k for k in keys] + (list(SEEN_COLUMNS) if dates is not None else []))
    for i, r in enumerate(records):
        w.writerow(["" if r.get(k) is None else r.get(k) for k in keys] + (list(dates[i]) if dates is not None else []))
    return buf.getvalue().encode("utf-8-sig")   # 엑셀이 한글을 깨뜨리지 않게


VOLATILITY_MIN_SEEN = 20     # 이만큼 다시 받아 본 열만 판정한다(적으면 "모름")
FIXED_RATE = 0.02            # 이하로 바뀌면 고정부(신원·기준 후보)
CHANGING_RATE = 0.10         # 이상으로 바뀌면 변경부(상태 후보)


def column_volatility(source_id: int, url: str) -> list[dict]:
    """목록의 열마다 변화 — 다시 받아 본 수·바뀐 수·비율과 판정(fixed·changing·unknown). 재서 가른다: 고정부는 지식
    (신원·기준), 변경부는 정보(상태)다 — 다만 관찰한 기간 안의 판정이고, 사람이 층위를 확정한다(내용 온톨로지 스키마)."""
    path = _dataset_dir(source_id) / f"{_tag(url)}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return []
    vol = data.get("volatility") or {}
    out = []
    for c in data.get("columns") or []:
        v = vol.get(c["key"]) or {"seen": 0, "changed": 0}
        rate = v["changed"] / v["seen"] if v["seen"] else None
        hint = ("unknown" if v["seen"] < VOLATILITY_MIN_SEEN else
                "fixed" if rate <= FIXED_RATE else "changing" if rate >= CHANGING_RATE else "unknown")
        out.append({"name": c.get("label") or c["key"], "key": c["key"], "seen": v["seen"],
                    "changed": v["changed"], "rate": rate, "hint": hint})
    return out


def merge_dataset(source_id: int, ds: dict, today: str) -> tuple[dict, dict]:
    """받은 목록을 그 화면의 누적본에 합친다 — (저장할 CSV 파일[_stage가 받는 모양], 요약). 빠짐없이 받았으면 오늘을 다음 증분의
    시작일(last)로 남긴다. 덜 받았으면 last를 그대로 둔다(다음에 그날부터 다시 받는다)."""
    folder = _dataset_dir(source_id)
    folder.mkdir(parents=True, exist_ok=True)
    tag = _tag(ds["url"])
    path, meta_path = folder / f"{tag}.json", folder / f"{tag}.meta.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    key = ds["key"] or old.get("key") or ""
    rows = {_record_key(key, r): r for r in old.get("records") or []}
    counts = {"new": 0, "changed": 0, "same": 0}
    # 열마다 바뀐 비율 — 다시 받은 건(같은 키)에서 그 열이 몇 번 보였고 몇 번 바뀌었나(누적). 거의 안 바뀌는 열은
    # 신원·기준(고정부), 자주 바뀌는 열은 상태(변경부) 후보다(column_volatility). 증분 조회라 같은 건을 다시 받을
    # 때만 센다 — 처음 받은 건은 비교할 것이 없다.
    volatility = {k: dict(v) for k, v in (old.get("volatility") or {}).items()}
    # 건마다 처음 받은 날과 마지막으로 바뀐 날 — 상태 정보의 관측 시점이다(CSV의 「수집 처음」·「수집 바뀜」)
    seen = dict(old.get("seen") or {})
    for r in ds["records"]:
        k = _record_key(key, r)
        prev = rows.get(k)
        counts["new" if prev is None else "same" if prev == r else "changed"] += 1
        if prev is not None:
            for col in set(prev) | set(r):
                v = volatility.setdefault(col, {"seen": 0, "changed": 0})
                v["seen"] += 1
                v["changed"] += int(prev.get(col) != r.get(col))
        first, changed = (seen.get(k) or [today, today])
        seen[k] = [first, today if prev is None or prev != r else changed]
        rows[k] = r
    labels = {c["key"]: c["label"] for c in old.get("columns") or [] if c.get("label")}
    labels.update({c["key"]: c["label"] for c in ds["columns"] if c["label"]})
    order = [c["key"] for c in ds["columns"]]
    order += [c["key"] for c in old.get("columns") or [] if c["key"] not in order]
    columns = [{"key": k, "label": labels.get(k, "")} for k in order]
    last = today if ds["complete"] else old.get("last", "")
    records = list(rows.values())
    meta = {"screen": ds["screen"], "url": ds["url"], "key": key, "last": last, "rows": len(records),
            "total": ds["total"], "complete": ds["complete"], "since": ds["since"], "updated": today}
    seen = {k: v for k, v in seen.items() if k in rows}
    path.write_text(json.dumps({**meta, "columns": columns, "records": records, "volatility": volatility,
                                "seen": seen}, ensure_ascii=False), encoding="utf-8")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    name = _folder_name(ds["screen"])[:60] + " 목록.csv"
    dates = [seen.get(k) or ["", ""] for k in rows]
    sheet = {"url": f"{ds['url'].split('#')[0]}#{quote(ds['screen'] + ' 목록')}", "name": name,
             "text": f"{ds['screen']} — 누적 목록", "page": ds["url"].split("#")[0], "ext": ".csv",
             "data": _dataset_csv(columns, records, dates)}
    return sheet, {**meta, **counts, "got": len(ds["records"])}


def _merge_datasets(row: InfoSource, datasets: list[dict]) -> tuple[list[dict], list[dict], list[str]]:
    today = datetime.now().date().isoformat()   # 북마크가 날짜 칸에 넣는 날과 같은 달력(서버의 지역 날짜)
    sheets, summaries, notes = [], [], []
    for ds in datasets:
        sheet, summary = merge_dataset(row.id, ds, today)
        sheets.append(sheet)
        summaries.append(summary)
        whole = f"/전체 {summary['total']}건" if summary["total"] is not None else ""
        done = " 빠짐없음" if summary["complete"] else " — 덜 받음(다음에 같은 날부터 다시 받습니다)"
        start = f"{summary['since']}부터" if summary["since"] else "처음부터"
        notes.append(f"목록 · {summary['screen']}: {start} 이번 {summary['got']}건{whole}{done}"
                     f" · 누적 {summary['rows']}건(새 {summary['new']} · 바뀜 {summary['changed']})")
    return sheets, summaries, notes


def dataset_marks(row: InfoSource) -> dict[str, str]:
    """화면마다 지난번에 빠짐없이 받은 날 — 북마크가 @last 자리에 넣는다."""
    folder, out = _dataset_dir(row.id), {}
    for s in query_screens(row):
        meta = folder / f"{_tag(s['url'])}.meta.json"
        try:
            last = json.loads(meta.read_text(encoding="utf-8")).get("last") if meta.is_file() else ""
        except (OSError, ValueError):
            last = ""
        if last:
            out[s["url"]] = last
    return out


def served_screens(row: InfoSource) -> list[dict]:
    """북마크에 보내는 수집 조건 — 저장한 조건에 화면마다 지난 수집일(last)을 붙인다. last는 판(queries_version)에
    넣지 않는다: 수집할 때마다 바뀌는 값이라, 넣으면 늘 "옛 북마크"가 된다."""
    from . import skills  # noqa: PLC0415 — skills가 이 모듈을 쓴다

    marks = dataset_marks(row)
    # 스킬의 입력 자리({이름})는 기본값으로 — 북마크·봇이 글자 그대로 넣지 않게(스킬 실행은 부를 때의 값으로, skills.run)
    return [{**skills.with_defaults(s), **({"last": marks[s["url"]]} if s["url"] in marks else {})}
            for s in query_screens(row)]


def _submit_result(source_id: int, result: dict) -> None:
    """테스트에서 인라인으로 바꾸는 큐 경계(브라우저 스캔)."""
    jobs.submit(_result_job, source_id, result)


def _result_job(source_id: int, result: dict) -> None:
    from ..db import SessionLocal  # noqa: PLC0415

    with SessionLocal() as session:
        row = session.get(InfoSource, source_id)
        if row is None:
            return
        try:
            _finish(session, row, result, [
                "사용자 브라우저에서 읽은 결과입니다(로그인한 세션, 화면 캡처 없음).",
                *result.pop("stage_notes", [])])
        except Exception as e:  # noqa: BLE001
            _fail(session, source_id, e, "browser")
        finally:
            progress_end(source_id)


def _browser_result(row: InfoSource, payload) -> dict:
    """북마크(또는 서버 봇)의 결과 → _finish가 받는 모양. 목록은 누적본에 합치고, 받은 파일·담은 페이지는 둔다."""
    result = from_browser(row, payload)
    # 목록은 누적본에 합치고 누적 전체를 CSV로 — 우리가 만든 파일이라 받은 파일의 수·크기 상한을 거치지 않는다.
    sheets, result["datasets"], data_notes = _merge_datasets(row, result.pop("datasets"))
    # 받은 파일은 지금 둔다 — 큐로 넘길 결과에 수십 MB의 본문을 싣지 않는다.
    got, missed = _download(result.pop("downloads"), {}, result["origin"], limit=MAX_BROWSER_FILES)
    captured, capture_notes = _capture_files(result.pop("captures"))
    result["files"], result["stage_notes"] = _stage(row.id, sheets + captured + got)
    result["stage_notes"] = (_collected_notes(result["collected"]) + data_notes + capture_notes
                             + result["stage_notes"])
    if result.pop("replay", False):
        result["stage_notes"].insert(0, "봇 실행 — 화면은 지난 스캔 그대로이고, 수집 조건(녹화한 길)대로 다시 받은 "
                                        "결과입니다.")
    current = queries_version(row)
    if result.pop("queries_version") != current:
        result["stage_notes"].insert(0, (
            "옛 북마크로 돌았습니다 — 수집 조건이 바뀐 뒤 북마크를 다시 끌어다 놓지 않았습니다. 북마크를 다시 "
            "끌어다 놓고 다시 하세요." if current else
            "북마크에 지금은 없는 수집 조건이 실려 있었습니다(조건을 지운 뒤 북마크를 바꾸지 않았습니다)."))
    result["skipped"] += missed
    return result


def accept_browser_result(db: Session, row: InfoSource, payload) -> dict:
    """검사는 지금(틀리면 바로 400), 정리(LLM)는 큐에서 — 정리는 수십 초 걸린다."""
    _refuse_if_running(row)
    result = _browser_result(row, payload)
    row.status, row.error = "scanning", None
    row.scanned_at = datetime.now(timezone.utc)
    db.commit()
    progress_start(row.id, f"브라우저 스캔 결과를 받았습니다 — 화면 {len(result['pages'])}장, "
                           f"파일 {len(result['files'])}개")
    _submit_result(row.id, result)
    return {"pages": len(result["pages"]), "menu": len(result["menu_dom"]), "files": len(result["files"])}


# ---------------------------------------------------------------- 수집 조건(사람이 확정)
#
# 사이트에서 모으는 것은 **조회 결과 목록 전체와, 화면마다 고른 것** — 「파일」(엑셀·결과 표·행마다 상세의
# 첨부)이나 「페이지」(결과 목록 화면과 행마다 상세의 본문 자체 — 마크다운, 고르면 원본 HTML도)다(collect).
# 화면마다 조회 조건을 정해 두면
# 북마크릿이 그 화면에 채우고 조회한 뒤, 조회 응답에서 결과 목록을 찾아 쪽을 넘기며 전체를 받고(못 찾으면
# 엑셀 버튼·결과 표로 첫 쪽), 행마다 상세를 열어 첨부를 받는다(scanAgent.js). 목록은 화면마다 누적한다 —
# 날짜 칸을 @last로 두면 지난번에 빠짐없이 받은 날부터 받는다(증분). 조건은 LLM이 스캔한 조회 항목과 지난
# 수집 결과를 보고 제안하고, 사람이 고쳐 확정한다 — 확정한 조건이 북마크에 실린다.

MAX_QUERY_SCREENS = 30   # 메뉴 탐색이 100개까지 찾는다 — 정보 현황이 신규 화면을 더할 자리(예전 10)
MAX_CONDITIONS = 15
PAGE_FORMATS = ("md", "md_html")   # 「페이지」로 받을 때 — 마크다운만, 마크다운 + 원본 HTML
_DATE_FIELD = re.compile(r"일자|날짜|일시|기간|등록일|작성일|date|day", re.I)
_FROM_FIELD = re.compile(r"시작|부터|from|start|begin|~$", re.I)
_TO_FIELD = re.compile(r"종료|까지|to$|end", re.I)

QUERY_PROMPT = """사내 업무 사이트의 조회 화면마다 **수집 방법과 조회 조건**을 정한다. 목적은 그 화면이 보여 주는
목록을 **빠짐없이** 모으고, 그다음부터는 새로 생긴 것만 더 받는 것이다(전체 + 증분). 조건은 표본을 고르는 것이
아니라 "어떤 목록인가"를 정한다 — 목록을 좁히는 조건(부서·종류처럼 사람이 원하는 범위)만 쓰고, 상태·처리 여부처럼
지나간 것을 빼는 조건은 쓰지 않는다(빠진다). 출력은 JSON 객체 하나다(설명·코드펜스 없이).

{{"screens": [{{
  "url": "아래 화면의 url 그대로",
  "conditions": [{{"field": "칸 이름", "value": "값"}}],
  "why": "이 조건을 고른 이유 한 문장",
  "method": "open | path | url | record",
  "method_reason": "그 방법을 고른 근거 한 문장(아래 사실에서)",
  "search": "조회를 실행하는 버튼의 글자(모르면 빈 값)",
  "detail_column": "결과 표에서 상세를 여는 열의 이름 — tables에 있는 이름 그대로(모르면 빈 값)",
  "export": "결과를 파일로 내려받는 버튼의 글자(없거나 모르면 빈 값)",
  "key_column": "결과 표에서 한 건을 가르는 열의 이름(문서번호·요청번호처럼 겹치지 않는 것) — tables에 있는 이름 그대로(모르면 빈 값)",
  "risks": ["수집이 막힐 만한 점 — 짧게"]
}}]}}

수집 방법(method) — 화면을 여는 길:
- url: 주소로 열면 그 화면이 뜬다(지난 수집이 주소로 성공했거나, 메뉴 링크가 GET 주소다).
- path: 메뉴를 다시 눌러 연다 — has_path가 true일 때만(메뉴 탐색·녹화가 찾은 길이 있다).
- record: 주소로 열면 다른 화면이 뜨는데(지난 수집 메모에 "조건 칸을 찾지 못했습니다", "잘못된 접근" 등) 찾은
  길도 없다 — 사람이 한 번 녹화해야 한다.
- open: 사람이 그 화면을 열어 둔 채 북마크를 누르면 된다(탭·프레임 안의 화면이고 다른 길이 없을 때).

규칙:
- 조회할 가치가 있는 화면만(목록·조회 화면). 로그인·메인·설정·입력(등록) 화면은 뺀다.
- field는 그 화면의 fields에 있는 이름 그대로 쓴다. 비워 둘 칸은 넣지 않는다.
- 날짜·기간 칸: 시작 칸은 @last|@today-3y(지난번에 빠짐없이 받은 날부터 — 처음이면 3년 전부터. 사이트가 기간을
  더 짧게만 허용하면 그 길이로, 예: @last|@today-1y), 끝 칸은 @today. 한 항목에 시작·끝 칸이 둘이면(기간) 같은
  field를 두 번 쓴다 — 시작, 끝 순서로. 고정된 날짜·@today-1m 같은 짧은 기간은 쓰지 않는다(전체가 아니다).
- 지난 수집(last_collect)의 data는 조회 응답으로 받은 목록의 보고다: got(받은 건수)·total(전체 건수)·complete(빠짐
  없음)·end(멈춘 까닭: total·short·empty·one은 끝까지 감, repeat은 쪽 인자를 무시하는 서버, cap은 상한, error는 실패)·
  api(요청의 경로와 인자 이름). complete가 false면 그 까닭을 risks에 적고, 기간을 나누면 되는지 판단한다.
- 목록에서 고르는 칸의 값을 모르면 쓰지 않는다(화면 기본값 그대로 둔다). 지어낸 코드값을 쓰지 마라.
- search·export·detail_column은 사실(본문 발췌·표 머리글)에 보이는 것만 적는다. 지어내지 마라.

출처 이름: {name}
출처 메모: {note}

조회 화면(지난 수집 결과 포함):
{pages}
"""
METHODS = ("open", "path", "url", "record")


def query_candidates(row: InfoSource) -> list[dict]:
    """조건을 채울 수 있는 화면 — 스캔에서 조회 칸이 보인 화면(로그인 화면은 뺀다)."""
    return [{"url": p["url"], "title": p.get("title") or "", "kind": p.get("kind") or "",
             "info": p.get("info") or "", "fields": p.get("fields") or [],
             "tables": (p.get("tables") or [])[:3],
             **{k: p[k] for k in ("path", "start", "frame") if p.get(k)}}
            for p in (row.scan or {}).get("pages") or []
            if p.get("fields") and p.get("kind") != "login" and not p.get("requires_login")]


def query_screens(row: InfoSource) -> list[dict]:
    return list(row.query.screens or []) if row.query else []


def queries_version(row: InfoSource) -> str:
    """수집 조건의 판 — 내용의 해시. 북마크가 이 값을 싣고 다닌다: 조건을 저장한 뒤 북마크를 다시 끌어다
    놓지 않으면 옛 판으로 돌고, 그 결과를 올릴 때 알린다(accept_browser_result). 비었으면 ""."""
    screens = query_screens(row)
    if not screens:
        return ""
    return hashlib.sha256(json.dumps(screens, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


def clean_screens(row: InfoSource, screens) -> list[dict]:
    """사람이 보낸 조건 — 이 출처의 화면 주소만, 칸·값은 길이만 자른다(값은 사람이 정한다)."""
    from . import skills  # noqa: PLC0415 — skills가 이 모듈을 쓴다
    if not isinstance(screens, list):
        raise SourceError("수집 조건은 화면 목록입니다.")
    if len(screens) > MAX_QUERY_SCREENS:
        raise SourceError(f"수집할 화면은 {MAX_QUERY_SCREENS}개까지입니다.")
    origin, known = _origin(row.url), {c["url"]: c for c in query_candidates(row)}
    out, seen = [], set()
    for s in screens:
        if not isinstance(s, dict):
            continue
        url = _same(s.get("url"), origin)
        if not url:
            raise SourceError(f"이 출처의 화면 주소가 아닙니다: {_s(s.get('url'), 100) or '(비어 있음)'}")
        if url in seen:
            raise SourceError(f"같은 화면이 두 번 있습니다: {url}")
        seen.add(url)
        conditions = []
        for c in (s.get("conditions") if isinstance(s.get("conditions"), list) else [])[:MAX_CONDITIONS]:
            field = _s(c.get("field"), 80) if isinstance(c, dict) else ""
            if field:
                conditions.append({"field": field, "value": _s(c.get("value"), 200)})
        route = _route_in(s, origin)
        if "path" not in route and url in known:   # 사람이 보낸 것에 길이 없으면 스캔(탐색)이 찾은 길로
            route = {**_route_in(known[url], origin), **route}
        extra = {}
        hints = s.get("hints") if isinstance(s.get("hints"), dict) else {}
        hints = {k: _s(hints.get(k), 40) for k in ("search", "export") if _s(hints.get(k), 40)}
        if hints:
            extra["hints"] = hints
        if _s(s.get("key"), 80):   # 레코드를 가르는 열(표 머리글) — 목록을 누적할 때 같은 건을 알아본다
            extra["key"] = _s(s.get("key"), 80)
        if s.get("collect") == "page":   # 받을 것 — 「파일」이 기본이라 적지 않는다(지금 조건의 판이 그대로다)
            extra["collect"] = "page"
            extra["page_format"] = s.get("page_format") if s.get("page_format") in PAGE_FORMATS else "md"
        plan = s.get("plan") if isinstance(s.get("plan"), dict) else {}
        if plan.get("method") in METHODS:
            extra["plan"] = {"method": plan["method"], "reason": _s(plan.get("reason"), 300),
                             "risks": _strs(plan.get("risks"), 4, 120)}
        # 스킬 — 이 화면을 에이전트가 골라 부르는 일로(이름·용도·입력·출력·공개 범위, services/skills)
        skill = skills.clean(s.get("skill"), conditions)
        if skill:
            extra["skill"] = skill
        out.append({"screen": _s(s.get("screen"), 200) or (known.get(url) or {}).get("title") or url, "url": url,
                    "conditions": conditions, **route, **extra})
    skills.check_unique(out)
    return out


RECORD_AGENT = "gpax-record/1"
MAX_CANDIDATES = 150

REPAIR_PROMPT = """사내 업무 사이트에서 저장해 둔 길을 다시 밟다가 막혔다. 화면이 조금 바뀐 것이다. 아래 '지금 화면에
있는 것' 중에서만 골라 고친다 — 목록에 없는 것을 지어내지 마라. 맞는 것이 없으면 고르지 않는다.
출력은 JSON 객체 하나다(설명·코드펜스 없이).

{kind_rule}

화면: {screen}
막힌 곳:
{facts}
"""
_STEP_RULE = ('{"pick": 후보 번호(0부터) 또는 null, "reason": "고른 이유 한 문장"} — 찾던 요소와 같은 일을 하는'
              ' 후보(메뉴 이름이 조금 바뀌었거나 위치가 옮겨진 것)를 고른다. 무언가를 바꾸는 버튼(저장·삭제·승인)은 고르지 않는다.')
_FIELDS_RULE = ('{"fields": {"못 찾은 칸": "지금 있는 칸"}, "reason": "한 문장"} — 같은 뜻의 칸만 잇는다(이름이 바뀐 것).'
                ' 모르는 칸은 넣지 않는다.')


def _similar(a: str, b: str) -> float:
    """글자만 견준다 — 띄어쓰기·괄호·기호는 빼고(공지조회(구) ≈ 공지 조회)."""
    def bare(t: str) -> str:
        return re.sub(r"[\W_]+", "", t or "")
    return difflib.SequenceMatcher(None, bare(a), bare(b)).ratio()


def _pick_similar(target: dict, candidates: list[dict]) -> int | None:
    """LLM 없이 — 글자가 가장 비슷한 후보(충분히 비슷할 때만). 스크립트(onclick)는 같은 함수를 부르는
    메뉴끼리 다 비슷해서 글자를 이기면 엉뚱한 메뉴를 고른다 — 동점을 가르는 데만 조금 쓴다."""
    best, top = None, 0.6
    for i, c in enumerate(candidates):
        if c.get("tag") != target.get("tag"):
            continue
        text = _similar(target.get("text", ""), c.get("text", ""))
        code = difflib.SequenceMatcher(None, target.get("code", ""), c.get("code", "")).ratio()             if target.get("code") and c.get("code") else 0
        if text >= 0.6 and text + 0.05 * code > top:
            best, top = i, text + 0.05 * code
    return best


def suggest_repair(db: Session, row: InfoSource, url: str) -> dict:
    """막힌 화면의 고칠 길 — 지난 스캔이 보고한 막힌 곳과 그 자리의 실제 요소로. 저장하지 않는다(사람이 적용)."""
    screen = next((s for s in query_screens(row) if s["url"] == url), None)
    if screen is None:
        raise SourceError("수집 조건에 없는 화면입니다.")
    report = next((c.get("repair") for c in (row.scan or {}).get("collected") or []
                   if c.get("url") == url and c.get("repair")), None)
    if report is None:
        raise SourceError("지난 스캔에서 이 화면이 막힌 기록이 없습니다 — 북마크로 다시 스캔·수집한 뒤 하세요.")
    provider = llm.default_provider(db)
    fixed, via, reason = copy.deepcopy(screen), "similar", ""
    if report["kind"] == "step":
        if report["step"] >= len(fixed.get("path") or []):
            raise SourceError("막힌 단계가 지금 저장된 길에 없습니다 — 길이 바뀌었으면 다시 스캔하세요.")
        cands = report["candidates"]
        if not cands:
            raise SourceError("막힌 자리의 틀이 보이지 않아 고를 것이 없습니다 — 다시 녹화하세요.")
        pick = None
        if provider is not None:
            facts = json.dumps({"찾던 요소": report["target"],
                                "지금 화면에 있는 것": [{"번호": i, **c} for i, c in enumerate(cands)]},
                               ensure_ascii=False)[:30000]
            try:
                data = _parse(llm.chat_completion(provider, [{"role": "user", "content": REPAIR_PROMPT.format(
                    kind_rule=_STEP_RULE, screen=screen["screen"], facts=facts)}], db))
                if isinstance(data.get("pick"), int) and 0 <= data["pick"] < len(cands):
                    pick, via, reason = data["pick"], "llm", _s(data.get("reason"), 300)
            except Exception as e:  # noqa: BLE001 — 비슷한 것으로라도 제안한다
                reason = f"LLM 실패 — 비슷한 글자로 골랐습니다: {str(e)[:100]}"
        if pick is None:
            pick = _pick_similar(report["target"], cands)
            via = "similar"
        if pick is None:
            raise SourceError("고칠 요소를 고르지 못했습니다 — 메뉴가 크게 바뀌었으면 다시 녹화하세요.")
        old = fixed["path"][report["step"]]["target"]
        fixed["path"][report["step"]]["target"] = cands[pick]
        change = (f"{report['step'] + 1}번째 단계: '{old.get('text') or old.get('tag')}' → "
                  f"'{cands[pick].get('text') or cands[pick].get('tag')}'")
    else:
        mapping: dict[str, str] = {}
        if provider is not None:
            facts = json.dumps({"못 찾은 칸": report["missing"], "지금 있는 칸": report["seen"]}, ensure_ascii=False)
            try:
                data = _parse(llm.chat_completion(provider, [{"role": "user", "content": REPAIR_PROMPT.format(
                    kind_rule=_FIELDS_RULE, screen=screen["screen"], facts=facts)}], db))
                raw = data.get("fields") if isinstance(data.get("fields"), dict) else {}
                mapping = {k: v for k, v in raw.items() if k in report["missing"] and v in report["seen"]}
                if mapping:
                    via, reason = "llm", _s(data.get("reason"), 300)
            except Exception as e:  # noqa: BLE001
                reason = f"LLM 실패 — 비슷한 이름으로 골랐습니다: {str(e)[:100]}"
        if not mapping:
            for m in report["missing"]:
                near = difflib.get_close_matches(m, report["seen"], n=1, cutoff=0.6)
                if near:
                    mapping[m] = near[0]
            via = "similar"
        if not mapping:
            raise SourceError("바뀐 칸을 짝짓지 못했습니다 — 수집 조건에서 칸을 직접 고르세요.")
        fixed["conditions"] = [{**c, "field": mapping.get(c["field"], c["field"])} for c in fixed["conditions"]]
        change = ", ".join(f"'{k}' → '{v}'" for k, v in mapping.items())
    return {"kind": report["kind"], "change": change, "reason": reason, "via": via,
            "screen": clean_screens(row, [fixed])[0]}


def accept_recording(db: Session, row: InfoSource, payload, actor: str) -> dict:
    """녹화 하나를 수집 조건의 화면 하나로 — 같은 화면(주소·이름이 같다)이면 바꾸고, 아니면 더한다."""
    origin = _check_payload(row, payload, RECORD_AGENT, "녹화")
    recipe = payload.get("recipe") if isinstance(payload.get("recipe"), dict) else {}
    url = _same(recipe.get("url"), origin)
    if not url:
        raise SourceError("녹화에 이 출처의 화면 주소가 없습니다.")
    name = _s(recipe.get("screen"), 200) or url
    screens = query_screens(row)
    replaced = next((s for s in screens if s["url"].split("#")[0] == url and s["screen"] == name), {})
    kept = [s for s in screens if s is not replaced]
    # 메뉴를 POST로 여는 사이트는 화면마다 주소가 같다 — 이름을 붙여 가른다(북마크는 # 앞만 연다).
    if any(s["url"] == url for s in kept):
        url = f"{url}#{quote(name)}"
    cleaned = clean_screens(row, [{**recipe, "screen": name, "url": url,
                                   "conditions": recipe.get("conditions") or [],
                                   **{k: replaced[k] for k in ("collect", "page_format", "skill") if k in replaced}}])[0]
    screens = [s for s in kept if s["url"] != cleaned["url"]] + [cleaned]
    if len(screens) > MAX_QUERY_SCREENS:
        raise SourceError(f"수집할 화면은 {MAX_QUERY_SCREENS}개까지입니다 — 쓰지 않는 화면을 빼고 다시 올리세요.")
    set_queries(db, row, screens, actor)
    return cleaned


def set_queries(db: Session, row: InfoSource, screens: list[dict], actor: str) -> list[dict]:
    if row.query is None:
        row.query = InfoSourceQuery(screens=[])
    row.query.screens = screens
    row.query.updated_by = actor
    row.query.updated_at = datetime.now(timezone.utc)
    db.commit()
    return screens


# 증분의 시작 — 지난번에 빠짐없이 받은 날, 처음이면 3년 전부터(scanAgent.js since).
FIRST_SINCE = "@last|@today-3y"


def _date_guess(fields: list[str]) -> list[dict]:
    """LLM 없이 — 날짜 칸만 전체 + 증분으로(시작 칸은 지난 수집일·처음이면 3년 전, 끝 칸은 오늘)."""
    out = []
    for f in fields:
        if not _DATE_FIELD.search(f):
            continue
        if _TO_FIELD.search(f):
            out.append({"field": f, "value": "@today"})
        elif _FROM_FIELD.search(f):
            out.append({"field": f, "value": FIRST_SINCE})
        else:  # 한 칸 이름에 시작·끝이 함께 있다(기간) — 같은 이름을 두 번, 시작·끝 순서로
            out += [{"field": f, "value": FIRST_SINCE}, {"field": f, "value": "@today"}]
    return out


def _analysis_facts(row: InfoSource, pages: list[dict]) -> list[dict]:
    """LLM에 주는 사실 — 화면의 구조와 **지난 수집이 어떻게 됐는지**(어떤 길로 열었고 어디서 막혔나)."""
    collected = {c.get("url"): c for c in (row.scan or {}).get("collected") or []}
    by_url = {p["url"]: p for p in (row.scan or {}).get("pages") or []}
    out = []
    for p in pages:
        last = collected.get(p["url"]) or {}
        out.append({
            "url": p["url"], "title": p["title"], "kind": p["kind"], "info": p["info"][:200],
            "fields": p["fields"], "tables": p["tables"], "has_path": bool(p.get("path")),
            "text": str((by_url.get(p["url"]) or {}).get("text") or "")[:400],
            **({"last_collect": {k: last.get(k) for k in ("via", "rows", "details", "files", "notes", "data")}}
               if last else {}),
        })
    return out


def _plan_guess(row: InfoSource, page: dict) -> dict:
    """LLM 없이 — 찾은 길이 있으면 메뉴 길, 지난 수집이 주소로 칸을 못 찾았으면 녹화, 아니면 주소."""
    last = next((c for c in (row.scan or {}).get("collected") or [] if c.get("url") == page["url"]), {})
    if page.get("path"):
        return {"method": "path", "reason": "메뉴 탐색·녹화가 찾은 길이 있습니다.", "risks": []}
    if any("조건 칸을 찾지 못했" in n or "그 화면이 아닙니다" in n for n in last.get("notes") or []):
        return {"method": "record", "reason": "주소로 열면 조건 칸이 없는 화면이 떴습니다 — 녹화로 길을 보여 주세요.",
                "risks": []}
    return {"method": "url", "reason": "주소로 엽니다(지난 수집 기록이 없거나 주소로 됐습니다).", "risks": []}


def _detail_of(page: dict, column: str) -> dict | None:
    """상세를 여는 열 이름 → 몇 번째 칸인지(표 머리글에서). 모르는 이름이면 없음."""
    column = column.strip()
    for table in page.get("tables") or []:
        if column in table:
            return {"col": table.index(column), "tag": "a"}
    return None


def suggest_queries(db: Session, row: InfoSource) -> dict:
    """화면마다 수집 방법과 조회 조건 분석 — 저장하지 않는다. 정보 현황의 제안(services/coverage)이 신규 화면에 쓴다.
    지어낸 화면·칸·열은 버리고, 찾은 길이 없는데 '메뉴 길'이라 하면 '녹화 필요'로 낮춘다."""
    pages = query_candidates(row)
    if not pages:
        return {"screens": [], "notes": [
            "조회 칸이 보인 화면이 없습니다 — 조회 화면을 연 상태로 브라우저 스캔을 하고 다시 받으세요."]}
    by_url = {p["url"]: p for p in pages}
    provider = llm.default_provider(db)
    notes: list[str] = []
    picked: list[dict] = []
    if provider is not None:
        text = QUERY_PROMPT.format(name=row.name, note=(row.note or "(없음)")[:500],
                                   pages=json.dumps(_analysis_facts(row, pages), ensure_ascii=False)[:30000])
        try:
            data = _parse(llm.chat_completion(provider, [{"role": "user", "content": text}], db))
            picked = data.get("screens") if isinstance(data.get("screens"), list) else []
        except Exception as e:  # noqa: BLE001 — 분석이 없을 뿐, 사람이 직접 정하면 된다
            notes.append(f"LLM 분석 실패 — 날짜 칸과 지난 수집 기록으로만 정했습니다: {str(e)[:200]}")
    else:
        notes.append("기본 LLM 프로바이더가 없어 날짜 칸과 지난 수집 기록으로만 정했습니다.")
    screens, dropped = [], []
    for s in picked:
        page = by_url.get(str(s.get("url") or "")) if isinstance(s, dict) else None
        if page is None:
            continue
        conditions = []
        for c in s.get("conditions") if isinstance(s.get("conditions"), list) else []:
            field = _s(c.get("field"), 80) if isinstance(c, dict) else ""
            if field not in page["fields"]:
                dropped.append(field)
                continue
            conditions.append({"field": field, "value": _s(c.get("value"), 200)})
        method = s.get("method") if s.get("method") in METHODS else _plan_guess(row, page)["method"]
        reason = _s(s.get("method_reason"), 300)
        if method == "path" and not page.get("path"):
            method, reason = "record", (reason + " — 찾은 길이 없어 녹화가 필요합니다").strip(" —")
        detail = _detail_of(page, _s(s.get("detail_column"), 80)) if s.get("detail_column") else None
        key = _s(s.get("key_column"), 80)
        if key and not any(key in t for t in page.get("tables") or []):
            dropped.append(key)
            key = ""
        screens.append({
            "screen": page["title"] or page["url"], "url": page["url"],
            "conditions": conditions[:MAX_CONDITIONS], "why": _s(s.get("why"), 300),
            "plan": {"method": method, "reason": reason, "risks": _strs(s.get("risks"), 4, 120)},
            "hints": {k: _s(s.get(k), 40) for k in ("search", "export") if _s(s.get(k), 40)},
            **({"detail": detail} if detail else {}), **({"key": key} if key else {}),
            **{k: page[k] for k in ("path", "start", "frame") if page.get(k)},
        })
    if not screens:
        screens = [{"screen": p["title"] or p["url"], "url": p["url"],
                    "conditions": _date_guess(p["fields"]), "why": "", "plan": _plan_guess(row, p),
                    **{k: p[k] for k in ("path", "start", "frame") if p.get(k)}}
                   for p in pages if _date_guess(p["fields"]) or p.get("kind") == "list"]
    if dropped:
        notes.append(f"화면에 없는 칸을 버렸습니다: {', '.join(sorted(set(f for f in dropped if f))[:5])}")
    # 받을 것(파일·페이지)은 사람이 정한다 — 분석이 다시 제안해도 지금 조건의 것을 그대로 잇는다
    current = {s["url"]: s for s in query_screens(row)}
    for s in screens:
        s.update({k: current[s["url"]][k] for k in ("collect", "page_format", "skill") if k in current.get(s["url"], {})})
    return {"screens": screens[:MAX_QUERY_SCREENS], "notes": notes}


# ---------------------------------------------------------------- 저장(admin 결정)

def create_store(db: Session, name: str, folder: str, organization_id: int) -> storage.Store:
    """새 저장소를 부서 소속으로 DB에 등록한다. 원본 문서는 디스크에 남는다."""
    if not storage._NAME_RE.match(name or ""):
        raise SourceError("저장소 이름은 소문자·숫자·하이픈(40자 이내)이어야 합니다.")
    from ..models import DocumentStore, Organization  # noqa: PLC0415
    if organization_id is None or db.get(Organization, organization_id) is None:
        raise SourceError("새 저장소의 소속 부서를 선택하세요.")
    path = Path((folder or "").strip().strip('"'))
    if not path.is_absolute():
        raise SourceError("폴더는 절대 경로여야 합니다(예: D:\\docs\\sources\\hr-portal).")
    try:
        path = storage.check_allowed_root(path)
    except storage.StorageError as e:
        raise SourceError(str(e))
    current = storage.stores(db)
    if any(s.name == name for s in current):
        raise SourceError(f"이미 있는 저장소 이름입니다: {name}")
    registered = [Path(r.root_path).resolve() for r in db.query(DocumentStore).all()]
    registered.append(storage.store(storage.INTERNAL_STORE, db).root)
    for existing_root in registered:
        s = next((item for item in current if item.root == existing_root), None)
        display = s.name if s else str(existing_root)
        if path == existing_root or path.is_relative_to(existing_root) or existing_root.is_relative_to(path):
            raise SourceError(f"기존 저장소({display}: {existing_root})와 폴더가 겹칩니다 — 같은 문서가 "
                              "두 번 색인됩니다.")
    path.mkdir(parents=True, exist_ok=True)
    db.add(DocumentStore(name=name, root_path=str(path), organization_id=organization_id,
                         read_only=False, active=True))
    db.flush()
    return storage.Store(name, path, False, organization_id=organization_id)


def _folder_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "-", text).strip("-.")[:60] or "source"


def _menu_md(items: list[dict], depth: int = 0) -> list[str]:
    lines = []
    for item in items:
        label = item["label"]
        lines.append("  " * depth + (f"- [{label}]({item['url']})" if item.get("url") else f"- {label}"))
        lines += _menu_md(item.get("children") or [], depth + 1)
    return lines


def _tag(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:6]


def _page_name(p: dict) -> str:
    # 같은 화면은 늘 같은 이름 — 스캔마다 순번을 붙이면 순서만 바뀌어도 전부 다른 파일이 된다.
    return f"pages/{_folder_name(p.get('title') or 'page')[:40]}-{_tag(p['url'])}.md"


def file_paths(row: InfoSource) -> list[tuple[dict, str]]:
    """받은 파일마다 저장소 안 자리 — {출처 폴더}/{유형 폴더}/{파일 이름}. 이름이 겹치면 주소로 가른다."""
    folder, used, out = _folder_name(row.name), set(), []
    for f in (row.scan or {}).get("files") or []:
        rel = f"{folder}/{CATEGORIES[f['category']][1]}/{f['name']}"
        if rel.lower() in used:
            stem, ext = rel.rsplit(".", 1)
            rel = f"{stem}-{_tag(f['url'])}.{ext}"
        used.add(rel.lower())
        out.append((f, rel))
    return out


def render(row: InfoSource, places: dict[str, str] | None = None,
           held: dict[str, tuple[str, str]] | None = None) -> dict[str, str]:
    """저장할 문서들 — {상대경로: 마크다운}. 색인·온톨로지가 제목·표를 그대로 읽는다.

    places는 유형별로 고른 저장소 이름 — 내려받은 파일이 정리와 같은 저장소면 링크로, 다른
    저장소면 그 이름으로 적는다. held는 저장소에 이미 있어 쓰지 않은 파일(주소 → (저장소, 자리)) — 그 자리를 적는다."""
    scan_data = row.scan or {}
    places, held = places or {}, held or {}
    folder = _folder_name(row.name)
    head = [f"# {row.name}", "", f"- 출처: {row.url}", f"- 종류: {row.kind}",
            f"- 스캔: {row.scanned_at:%Y-%m-%d %H:%M}" if row.scanned_at else "- 스캔: -", ""]
    if scan_data.get("summary"):
        head += ["## 요약", "", scan_data["summary"], ""]
    if scan_data.get("keywords"):
        head += ["## 키워드", "", ", ".join(scan_data["keywords"]), ""]
    files: dict[str, str] = {}
    if row.kind == "web":
        head += ["## 메뉴 구성", "", *(_menu_md(scan_data.get("menu") or []) or ["(메뉴를 찾지 못함)"]), ""]
        head += ["## 조회 가능한 정보", "", "| 화면 | 종류 | 정보 | 조회 조건 |", "|---|---|---|---|"]
        for p in scan_data.get("pages") or []:
            title = (p.get("title") or p["url"]).replace("|", "/")
            name = _page_name(p)
            head.append(f"| [{title}]({name}) | {p.get('kind', '')} | "
                        f"{(p.get('info') or '').replace('|', '/')} | "
                        f"{', '.join(p.get('filters') or []).replace('|', '/')} |")
            body = [f"# {p.get('title') or p['url']}", "", f"- 주소: {p['url']}",
                    f"- 종류: {p.get('kind', '')}", f"- 출처: {row.name}", ""]
            if p.get("info"):
                body += ["## 조회 가능한 정보", "", p["info"], ""]
            if p.get("filters"):
                body += ["## 조회 조건", "", *(f"- {f}" for f in p["filters"]), ""]
            for table in p.get("tables") or []:
                body += ["## 표", "", "| " + " | ".join(c.replace("|", "/") for c in table) + " |",
                         "|" + "---|" * len(table), ""]
            if p.get("headings"):
                body += ["## 제목", "", *(f"- {h}" for h in p["headings"]), ""]
            if p.get("text"):
                body += ["## 본문 발췌", "", p["text"], ""]
            files[f"{folder}/{name}"] = "\n".join(body)
        placed = file_paths(row)
        if placed:
            head += ["", "## 내려받은 파일", "", "| 파일 | 종류 | 링크 글자 | 위치 |", "|---|---|---|---|"]
            for f, rel in placed:
                store = places.get(f["category"])
                where = (f"이미 있음 — 저장소 {held[f['url']][0]}: {held[f['url']][1]}" if f["url"] in held
                         else f"[{rel.split('/', 1)[1]}]({rel.split('/', 1)[1]})" if store == places.get("pages")
                         else f"저장소 {store}: {rel}" if store else f"저장 안 함 — {f['url']}")
                head.append(f"| {f['name'].replace('|', '/')} | {CATEGORIES[f['category']][0]} | "
                            f"{(f.get('text') or '').replace('|', '/')} | {where} |")
    elif row.kind == "api":
        if scan_data.get("openapi"):
            head += [f"- OpenAPI: {scan_data['openapi']}", ""]
        endpoints = scan_data.get("endpoints") or []
        head += ["## 조회 가능한 정보", "", "| 방식 | 경로 | 설명 | 조건 | 응답 필드 |", "|---|---|---|---|---|"]
        head += [f"| {e['method']} | `{e['path']}` | {e['summary'].replace('|', '/')} | "
                 f"{', '.join(e['params'])} | {', '.join(e['fields'])} |"
                 for e in endpoints if e["read_only"]]
        writes = [e for e in endpoints if not e["read_only"]]
        if writes:
            head += ["", "## 변경 API(조회 아님)", "", *(f"- {e['method']} `{e['path']}` {e['summary']}" for e in writes)]
        if scan_data.get("sample_shape") is not None:
            head += ["", "## 응답 모양", "", "```json",
                     json.dumps(scan_data["sample_shape"], ensure_ascii=False, indent=2), "```"]
    else:
        tools = scan_data.get("tools") or []
        head += ["## 조회 도구", "", "| 도구 | 설명 | 인자 |", "|---|---|---|"]
        head += [f"| `{t['name']}` | {t['description'].replace('|', '/')} | {', '.join(t['params'])} |"
                 for t in tools if t["read_only"]]
        writes = [t for t in tools if not t["read_only"]]
        if writes:
            head += ["", "## 변경 도구", "", *(f"- `{t['name']}` {t['description']}" for t in writes)]
    files[f"{folder}/index.md"] = "\n".join(head) + "\n"
    return files


def _legacy_saved(row: InfoSource) -> list[dict]:
    """저장 목록을 남기기 전에 저장한 출처 — 그때는 화면 문서에 순번(01-…)을 붙였다. 이름 규칙이
    바뀌었으니 그 문서들을 지난번 저장으로 쳐야 새 이름과 두 벌이 되지 않는다."""
    store = storage.store(row.target_store) if row.target_store else None
    if store is None:
        return []
    folder = _folder_name(row.name)
    return [{"category": "pages", "store": store.name, "path": f"{folder}/pages/{p.name}"}
            for p in sorted((store.root / folder / "pages").glob("[0-9][0-9]-*.md"))]


def _sha_of(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def held_files(store: storage.Store, files: list[dict], *, from_index: bool = False) -> dict[str, str]:
    """저장소에 **이미 있는** 같은 내용의 파일 — {sha: 저장소 안 상대경로}. files는 [{size, sha}].

    이름·폴더가 달라도 내용이 같으면 확보한 데이터다(사람이 올려 두었거나, 우리가 쓴 것을 사람이 직접 옮겼다).
    크기가 같은 파일만 열어 본다. from_index면 색인의 목록(docs)으로 고른다 — 싸지만 주기 색인(15분)만큼 늦다(판정용).
    아니면 디스크를 훑는다(저장용 — 쓸지 말지는 지금 디스크로 정한다). 점 폴더(휴지통·캐시)는 어느 쪽이든 빠진다.
    """
    want: dict[int, set[str]] = {}
    for f in files:
        if f.get("sha") and isinstance(f.get("size"), int):
            want.setdefault(f["size"], set()).add(f["sha"])
    if not want:
        return {}
    if from_index:
        if not storage.indexed(store) or not docsearch.index_path(store.name).exists():
            return {}
        conn = docsearch._connect(store.name)
        try:
            marks = ",".join("?" * len(want))
            candidates = [(r["path"], r["size"]) for r in conn.execute(
                f"SELECT path, size FROM docs WHERE size IN ({marks}) ORDER BY path", list(want))]
        finally:
            conn.close()
    else:
        found, _ = docsearch._candidates(store.root)
        candidates = [(rel, size) for rel, size, _ in found if size in want]
    out: dict[str, str] = {}
    for rel, size in candidates:
        try:
            sha = _sha_of(storage.resolve(store.root, rel))
        except (OSError, storage.StorageError):
            continue
        if sha in want[size]:
            out.setdefault(sha, rel)
    return out


def save(db: Session, row: InfoSource, targets: dict) -> dict:
    """유형마다 고른 저장소에 쓴다. targets = {유형: {mode: existing|new|skip, store, path}}.

    같은 자리의 내용이 같으면 쓰지 않고(색인도 그대로), 바뀌었으면 덮어쓴다. 지난번에 이 출처가
    썼는데 이번에 없는 파일은 휴지통으로 옮긴다 — 저장 안 함으로 둔 유형은 건드리지 않는다.
    """
    if row.status not in ("scanned", "saved") or not row.scan:
        raise SourceError("스캔이 끝난 출처만 저장할 수 있습니다.")
    categories = categories_of(row.scan)
    unknown = set(targets) - set(categories)
    if unknown:
        raise SourceError(f"이 스캔에 없는 저장 유형입니다: {', '.join(sorted(unknown))}")
    chosen: dict[str, dict] = {}
    for category in categories:
        t = targets.get(category) or {"mode": "skip"}
        mode, name = str(t.get("mode") or ""), str(t.get("store") or "")
        if mode == "skip":
            continue
        if mode not in ("existing", "new"):
            raise SourceError("mode는 existing·new·skip 중 하나입니다.")
        chosen[category] = {"mode": mode, "store": name, "path": str(t.get("path") or ""),
                            "organization_id": t.get("organization_id")}
    if not chosen:
        raise SourceError("저장할 유형을 하나 이상 고르세요.")
    new_locations: dict[str, tuple[str, int | None]] = {}
    for target in chosen.values():
        if target["mode"] != "new":
            continue
        location = (target["path"], target["organization_id"])
        previous = new_locations.setdefault(target["store"], location)
        if previous != location:
            raise SourceError("같은 새 저장소는 모든 유형에서 경로와 소속 부서가 같아야 합니다.")

    # 쓰기 전에 다 확인한다 — 새 저장소를 만든 뒤에 다른 유형에서 막히면 빈 저장소만 남는다.
    plan: list[tuple[str, str, bytes, str]] = []   # (유형, 상대경로, 내용, 받은 주소 — 정리 문서는 "")
    for f, rel in file_paths(row):
        if f["category"] in chosen:
            staged = staged_file(row, f)
            if not staged.is_file():
                raise SourceError("받아 둔 파일이 없습니다 — 다시 스캔한 뒤 저장하세요.")
            plan.append((f["category"], rel, staged.read_bytes(), f["url"]))
    stores: dict[str, storage.Store] = {}
    for c, t in chosen.items():
        if t["mode"] == "existing" and t["store"] not in stores:
            found = storage.store(t["store"])
            if found is None or found.hidden:
                raise SourceError(f"저장소를 찾을 수 없습니다: {t['store']}")
            if found.read_only:
                raise SourceError(f"잠긴 저장소에는 쓸 수 없습니다: {found.name}")
            stores[found.name] = found
    created = []
    for c, t in chosen.items():
        if t["mode"] == "new" and t["store"] not in stores:
            stores[t["store"]] = create_store(db, t["store"], t["path"],
                                                t["organization_id"])
            created.append(t["store"])
    places = {c: t["store"] for c, t in chosen.items()}
    # 확보한 것과 새로 받은 것을 가른다 — 제자리에 같은 내용이 없는 파일 중, 저장소의 다른 자리에 같은 내용이 있으면
    # (사람이 올려 두었거나 우리가 쓴 것을 직접 옮겼다) 다시 쓰지 않고 그 자리를 기록한다. 같은 내용을 두 벌 두면
    # 검색에 두 번 나오고 내용 분석도 두 번 한다.
    held: dict[str, tuple[str, str]] = {}    # 받은 주소 → (저장소, 이미 있는 자리)
    for name in {places[c] for c, *_ in plan}:
        store = stores[name]
        pending = [(rel, url, len(data), hashlib.sha256(data).hexdigest())
                   for c, rel, data, url in plan if places[c] == name]
        pending = [p for p in pending if _sha_of(storage.resolve(store.root, p[0])) != p[3]]
        found = held_files(store, [{"size": size, "sha": sha} for _, _, size, sha in pending])
        held.update({url: (name, found[sha]) for rel, url, _, sha in pending if sha in found})
    if "pages" in chosen:
        plan += [("pages", rel, text.encode("utf-8"), "") for rel, text in render(row, places, held).items()]

    written, same, kept, saved = [], [], [], []
    for category, rel, data, url in plan:
        store = stores[places[category]]
        sha = hashlib.sha256(data).hexdigest()
        if url in held:
            kept.append(f"{held[url][0]}:{held[url][1]}")
            # held — 우리가 쓴 것이 아니다: 사이트에서 없어져도 휴지통으로 보내지 않는다(아래)
            saved.append({"category": category, "store": store.name, "path": held[url][1], "sha": sha, "held": True})
            continue
        if _sha_of(storage.resolve(store.root, rel)) == sha:
            same.append(rel)
        else:
            written.append(storage.write_file(store, rel, data))
        saved.append({"category": category, "store": store.name, "path": rel, "sha": sha})
    keep = {(s["store"], s["path"]) for s in saved}
    removed, untouched = [], []
    for old in row.saved_files if row.saved_files is not None else _legacy_saved(row):
        # 저장 안 함으로 둔 유형만 그대로 둔다 — 이번 스캔에 그 유형이 아예 없으면 사이트에서 없어진 것이다.
        if old["category"] in categories and old["category"] not in chosen:
            untouched.append(old)
            continue
        if (old["store"], old["path"]) in keep or old.get("held"):
            continue   # held — 저장소에 원래 있던 파일: 기록만 했고 우리가 쓰지 않았다. 이번에 없으면 기록에서만 빠진다
        store = storage.store(old["store"])
        if store is None or store.read_only:
            continue
        try:
            storage.delete_file(store, old["path"])
            removed.append(f"{old['store']}:{old['path']}")
        except (FileNotFoundError, storage.StorageError):
            pass   # 사람이 이미 옮기거나 지웠다
    row.saved_files = saved + untouched
    row.status = "saved"
    row.target_store = places.get("pages") or next(iter(places.values()))
    row.saved_at = datetime.now(timezone.utc)
    db.commit()
    return {"stores": [{"store": s.name, "root": str(s.root), "created": s.name in created}
                       for s in stores.values()],
            "created": bool(created), "files": written, "same": same, "held": kept, "removed": removed}


# ---------------------------------------------------------------- 무인 수집(PAAS_SOURCE_UNATTENDED)

def by_bot(row: InfoSource) -> bool:
    """무인 수집을 서버 봇으로 하는가 — 수집 조건이 있고, 서버 스캔이 받지 못하는 화면(메뉴 길로 여는 화면·
    「파일」로 받는 화면)이 있거나 브라우저(북마크)로 읽은 출처면. 봇은 화면 목록을 다시 읽지 않으므로 북마크가
    찾은 길·조건을 고를 화면을 덮지 않는다."""
    screens = query_screens(row)
    return bool(screens) and ((row.scan or {}).get("via", "server") == "browser"
                              or any(s.get("path") or s.get("collect") != "page" for s in screens))


def collectable(db: Session) -> list[InfoSource]:
    """스케줄러가 도는 출처 — 웹사이트이고, 한 번 저장했고, 서버 스캔으로 읽었거나 서버 봇으로 받을 수 있는 것.
    브라우저(북마크)로 읽은 출처는 수집 조건이 있을 때만 — 서버 스캔은 그 결과(메뉴 탐색이 찾은 길·조건을 고를
    화면)를 덮지만, 서버 봇은 덮지 않는다."""
    if not get_settings().source_unattended:
        return []
    rows = db.execute(select(InfoSource).where(InfoSource.kind == "web").order_by(InfoSource.id)).scalars()
    return [r for r in rows if r.saved_files and ((r.scan or {}).get("via", "server") == "server" or by_bot(r))]


def collect(db: Session, row: InfoSource, actor: str = "scheduler") -> dict:
    """무인 수집 한 번 — 서버 스캔(또는 서버 봇, by_bot) 뒤 지난번 저장한 자리에 그대로 저장한다(사람이 고르던 저장
    위치를 다시 묻지 않는다). 서버 봇은 사이트가 로그인 화면을 내면 돌지 않는다(services/sourcebot).

    받은 화면이 모두 로그인 화면이면 저장하지 않는다 — 맡긴 세션이 만료된 것이고, 저장하면 로그인 화면이 저장해 둔
    정리를 덮고 지난번 파일은 「이번에 없는 것」으로 휴지통에 간다. 실패로 남겨 대시보드에 보이게 한다.
    이번에 새로 생긴 유형(지난번에 저장하지 않은 것)은 저장하지 않고 알린다 — 위치는 사람이 정한다."""
    from .. import audit  # noqa: PLC0415

    previous = {f["category"]: f["store"] for f in row.saved_files or []}
    if not previous:
        raise SourceError("저장한 적이 없는 출처입니다 — 한 번 스캔·저장한 뒤에 무인 수집이 돕니다.")
    _refuse_if_running(row)
    row.status, row.error = "scanning", None
    row.scanned_at = datetime.now(timezone.utc)
    db.commit()
    bot = by_bot(row)
    progress_start(row.id, "무인 수집 — " + ("서버 봇으로 수집 조건대로 받습니다" if bot else "서버 스캔을 시작합니다"))
    try:
        if bot:
            _run_bot(db, row)
        else:
            scan(db, row)
    except Exception as e:  # noqa: BLE001
        _fail(db, row.id, e, "browser" if bot else "server")
        raise SourceError(f"{'수집' if bot else '스캔'}하지 못했습니다: {str(e)[:300]}")
    finally:
        progress_end(row.id)
    pages = (row.scan or {}).get("pages") or []
    if not bot and (not pages or all(p.get("requires_login") for p in pages)):
        row.status = "failed"
        row.error = ("로그인 화면만 받았습니다 — 맡긴 세션(쿠키)이 만료됐습니다. 사이트에 다시 로그인해 쿠키를 새로 "
                     "맡기세요. 저장해 둔 것은 그대로입니다.")
        db.commit()
        raise SourceError(row.error)
    categories = categories_of(row.scan)
    result = save(db, row, {c: {"mode": "existing", "store": previous[c]} for c in categories if c in previous})
    out = {"written": len(result["files"]), "same": len(result["same"]), "held": len(result["held"]),
           "removed": len(result["removed"]),
           "pages": len(pages), "unsaved": [c for c in categories if c not in previous]}
    audit.record(db, actor, "source.collect", row.name, out)
    return out


def shot_path(row: InfoSource, n: int) -> Path | None:
    path = _shot_dir(row.id) / f"{n}.jpg"
    return path if path.is_file() else None


def trace_path(row: InfoSource) -> Path | None:
    path = _shot_dir(row.id) / TRACE_NAME
    return path if path.is_file() else None


def forget(row: InfoSource) -> None:
    shutil.rmtree(_shot_dir(row.id), ignore_errors=True)
    _actions_file(row.id).unlink(missing_ok=True)
    shutil.rmtree(_file_dir(row.id), ignore_errors=True)
    shutil.rmtree(_dataset_dir(row.id), ignore_errors=True)
