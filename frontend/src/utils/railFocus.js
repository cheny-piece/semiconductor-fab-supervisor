/**
 * Pure horizontal rail focus helper for mobile / narrow viewports.
 * Centers the active step or nav tab inside its horizontal scroll container
 * without affecting desktop layouts (strict no-op when no overflow) or vertical scroll.
 */

export function computeCenteredHorizontalScrollLeft({
  scrollLeft = 0,
  clientWidth = 0,
  scrollWidth = 0,
  containerLeft = 0,
  itemLeft = 0,
  itemWidth = 0,
} = {}) {
  const cw = Number(clientWidth) || 0;
  const sw = Number(scrollWidth) || 0;
  if (cw <= 0 || sw <= cw + 2) {
    return null;
  }
  const curLeft = Number(scrollLeft) || 0;
  const cLeft = Number(containerLeft) || 0;
  const iLeft = Number(itemLeft) || 0;
  const iWidth = Number(itemWidth) || 0;
  const maxScroll = Math.max(0, sw - cw);
  const delta = iLeft - cLeft - (cw - iWidth) / 2;
  return Math.max(0, Math.min(maxScroll, Math.round(curLeft + delta)));
}

export function centerChildInHorizontalRail(container, child) {
  if (
    !container ||
    !child ||
    typeof container.getBoundingClientRect !== "function" ||
    typeof child.getBoundingClientRect !== "function"
  ) {
    return false;
  }
  const cRect = container.getBoundingClientRect();
  const eRect = child.getBoundingClientRect();
  const nextLeft = computeCenteredHorizontalScrollLeft({
    scrollLeft: container.scrollLeft,
    clientWidth: container.clientWidth,
    scrollWidth: container.scrollWidth,
    containerLeft: cRect.left,
    itemLeft: eRect.left,
    itemWidth: eRect.width,
  });
  if (nextLeft === null) return false;
  if (Math.abs((Number(container.scrollLeft) || 0) - nextLeft) > 1) {
    container.scrollLeft = nextLeft;
  }
  return true;
}
