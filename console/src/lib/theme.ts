/**
 * 다크·라이트 테마 — <html data-theme>로 고른다(styles.css가 변수를 바꾼다).
 *
 * **기본은 브라우저(OS) 설정**(prefers-color-scheme)을 따른다. 사람이 토글로 고르면 그 값이 이 브라우저에 남는다 —
 * 단 브라우저 설정과 같은 쪽을 고르면 남긴 값을 지운다(다시 「브라우저 설정 따름」으로). 고른 값이 없는 동안에는 OS
 * 설정을 바꾸면 화면도 따라 바뀐다.
 *
 * 라이트는 work-square의 색(Mantine 기본 라이트 + LG Red)이다. CSS 변수를 못 쓰는 곳(차트의 SVG 속성 —
 * lib/viz.tsx)은 isLight()로 값을 고른다.
 */
export type Theme = 'dark' | 'light';

const KEY = 'paas-theme';
export const THEME_EVENT = 'paas:theme';
const QUERY = '(prefers-color-scheme: light)';

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
}

export function isLight(): boolean {
  return currentTheme() === 'light';
}

/** 브라우저(OS) 설정 — 알 수 없으면 다크(지금까지의 화면). */
export function systemTheme(): Theme {
  try {
    return window.matchMedia?.(QUERY).matches ? 'light' : 'dark';
  } catch {
    return 'dark';
  }
}

/** 사람이 고른 값 — 없으면 null(브라우저 설정을 따른다). */
export function storedTheme(): Theme | null {
  try {
    const v = localStorage.getItem(KEY);
    return v === 'light' || v === 'dark' ? v : null;
  } catch {
    return null;   // 저장소를 못 쓰는 브라우저(사생활 보호 모드 등)
  }
}

function apply(theme: Theme): void {
  if (document.documentElement.dataset.theme === theme) return;
  document.documentElement.dataset.theme = theme;
  // 차트처럼 그릴 때 값을 고르는 화면과 토글 아이콘이 다시 그려지게
  window.dispatchEvent(new CustomEvent<Theme>(THEME_EVENT, { detail: theme }));
}

/** 앱을 그리기 전에 부른다 — 첫 화면이 다른 색으로 번쩍이지 않게. 고른 값이 없으면 OS 설정 변경을 따라간다. */
export function initTheme(): void {
  document.documentElement.dataset.theme = storedTheme() ?? systemTheme();
  try {
    window.matchMedia?.(QUERY).addEventListener('change', () => {
      if (storedTheme() === null) apply(systemTheme());
    });
  } catch {
    /* 오래된 브라우저 — 처음 값만 따른다 */
  }
}

export function setTheme(theme: Theme): void {
  try {
    if (theme === systemTheme()) localStorage.removeItem(KEY);   // 브라우저 설정과 같으면 「따름」으로 돌아간다
    else localStorage.setItem(KEY, theme);
  } catch {
    /* 이번 창에서만 바뀐다 */
  }
  apply(theme);
}
