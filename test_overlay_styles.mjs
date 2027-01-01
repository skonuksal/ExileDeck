import assert from "node:assert/strict";
import { test } from "node:test";
import { COLORS, DEFAULT_COLORS, RARITY_COLORS, STYLE_OPTIONS, parseStyle, styleCss } from "./src/theme/styles.ts";

const luminance = hex => {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

// [text, background] as they meet in the overlay.
const PAIRS = [
  ["text", "panel"], ["accent", "panel"], ["muted", "panel"], ["hint", "panel"], ["unmatched", "panel"], ["warn", "panel"],
  ["text", "box"], ["accent", "box"], ["hint", "box"], ["quoteText", "box"], ["coinName", "box"], ["warn", "box"],
  ["accent", "summary"], ["summaryText", "summary"], ["warn", "summary"], ["warn", "warnBg"], ["error", "errorBg"],
  ["chipText", "chip"], ["chipOnText", "chipOn"], ["text", "searchDirty"],
  ["text", "listing"], ["listingText", "listing"], ["highlight", "listingOn"],
  ["muted", "inspect"], ["inspectProps", "inspect"], ["fractured", "inspect"], ["explicit", "inspect"], ["highlight", "inspect"],
  ["modOnText", "modOn"], ["range", "modOn"], ["modOffText", "modOff"], ["checkOff", "modOff"], ["rangeOff", "modOff"],
  ["stepText", "step"], ["focusText", "focus"],
];

test("unknown or missing styles fall back to the original look", () => {
  assert.equal(parseStyle(null), "exiledeck");
  assert.equal(parseStyle("removed-style"), "exiledeck");
  for (const { data } of STYLE_OPTIONS) assert.equal(parseStyle(data), data);
});

test("the original look sets no colors of its own", () => {
  assert.doesNotMatch(styleCss("exiledeck"), /--ed-\w+\s*:/);
});

test("every other style sets every color", () => {
  for (const { data } of STYLE_OPTIONS.filter(o => o.data !== "exiledeck")) {
    const css = styleCss(data);
    for (const name of Object.keys(DEFAULT_COLORS)) assert.ok(css.includes(`--ed-${name}:${COLORS[data][name]};`), `${data}: ${name}`);
  }
});

test("text of the added styles has a contrast of at least 4.5", () => {
  for (const { data } of STYLE_OPTIONS.filter(o => o.data !== "exiledeck")) {
    const colors = COLORS[data];
    for (const [text, background] of PAIRS) {
      const ratio = contrast(colors[text], colors[background]);
      assert.ok(ratio >= 4.5, `${data}: ${text} on ${background} is ${ratio.toFixed(2)}`);
    }
    for (const [rarity, color] of Object.entries(RARITY_COLORS[data])) {
      const ratio = contrast(color, colors.panel);
      assert.ok(ratio >= 4.5, `${data}: ${rarity} name is ${ratio.toFixed(2)}`);
    }
  }
});
