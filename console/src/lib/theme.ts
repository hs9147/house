/**
 * 다크·라이트 테마 — <html data-theme>로 고른다(styles.css가 변수를 바꾼다). 고른 값은 이 브라우저에 남는다.
 *
 * 라이트는 work-square의 색(Mantine 기본 라이트 + LG Red)이다. 기본은 다크(지금까지의 화면).
 * CSS 변수를 못 쓰는 곳(차트의 SVG 속성 — lib/viz.tsx)은 isLight()로 값을 고른다.
 */
export type Theme = 'dark' | 'light';

const KEY = 'paas-theme';
export const THEME_EVENT = 'paas:theme';

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
}

export function isLight(): boolean {
  return currentTheme() === 'light';
}

function stored(): Theme {
  try {
    return localStorage.getItem(KEY) === 'light' ? 'light' : 'dark';
  } catch {
    return 'dark';   // 저장소를 못 쓰는 브라우저(사생활 보호 모드 등)
  }
}

export function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
}

/** 앱을 그리기 전에 부른다 — 저장된 테마를 먼저 입혀 첫 화면이 다른 색으로 번쩍이지 않게. */
export function initTheme(): void {
  applyTheme(stored());
}

export function setTheme(theme: Theme): void {
  applyTheme(theme);
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    /* 이번 창에서만 바뀐다 */
  }
  // 차트처럼 그릴 때 값을 고르는 화면이 다시 그려지게
  window.dispatchEvent(new CustomEvent<Theme>(THEME_EVENT, { detail: theme }));
}
