/** Selectable looks of the price-check overlay. "exiledeck" is the original one and the default. */
export type StyleId="exiledeck"|"exiled-exchange"|"path-of-exile";

export const STYLE_OPTIONS:{label:string,data:StyleId}[]=[
  {label:"ExileDeck (Default)",data:"exiledeck"},
  {label:"Exiled Exchange",data:"exiled-exchange"},
  {label:"Path of Exile",data:"path-of-exile"},
];

/** Colors of the original look. The other styles replace every one of them. */
export const DEFAULT_COLORS={
  panel:"#0c1720",text:"#edf5fa",title:"#ffffff",accent:"#78decc",accentStrong:"#64d5bd",muted:"#9bb4c4",
  box:"#122431",boxBorder:"#243b49",summary:"#1b3342",summaryText:"#b0c7d5",line:"#294150",quoteText:"#a8c0cf",
  warnBg:"#3b2f12",warn:"#ffd487",errorBg:"#3b1d1d",error:"#ff9b8f",coinName:"#c7d9e3",
  chip:"#162530",chipText:"#c4d6e0",chipBorder:"#2b4250",chipOn:"#1f4b57",chipOnText:"#8ef0da",searchDirty:"#2a7a69",
  listing:"#1a303e",listingBorder:"#2b4554",listingText:"#9ab4c4",listingOn:"#234d5b",highlight:"#ffce6b",hint:"#8fa9ba",
  inspect:"#0a141c",inspectLine:"#1f3340",inspectProps:"#cbdbe6",fractured:"#e8c57b",explicit:"#a8ccf0",
  modOn:"#173945",modOnText:"#eef8fc",modOnBorder:"#59ccb4",modOff:"#111e27",modOffText:"#7d95a6",modOffBorder:"#223542",
  checkOff:"#5a7282",tagOff:"#6d8291",range:"#9fd8ff",rangeOff:"#5f7a8c",unmatched:"#8aa3b4",
  step:"#162a36",stepText:"#c7d9e3",stepBorder:"#2b4554",
  focus:"#275866",focusText:"#ffffff",focusRing:"#ffce6b",
};
export type ColorName=keyof typeof DEFAULT_COLORS;
type Colors=Record<ColorName,string>;

/** Based on the gray scale of Exiled Exchange 2 (MIT), with lighter grays where small text needs the contrast. */
const EXILED_EXCHANGE:Colors={
  panel:"#2d3748",text:"#edf2f7",title:"#ffffff",accent:"#cbd5e0",accentStrong:"#cbd5e0",muted:"#a0aec0",
  box:"#1a202c",boxBorder:"#4a5568",summary:"#2d3748",summaryText:"#a0aec0",line:"#4a5568",quoteText:"#a0aec0",
  warnBg:"#744210",warn:"#fbd38d",errorBg:"#742a2a",error:"#feb2b2",coinName:"#cbd5e0",
  chip:"#1a202c",chipText:"#cbd5e0",chipBorder:"#4a5568",chipOn:"#4a5568",chipOnText:"#ffffff",searchDirty:"#975a16",
  listing:"#1a202c",listingBorder:"#1a202c",listingText:"#a0aec0",listingOn:"#4a5568",highlight:"#faf089",hint:"#a0aec0",
  inspect:"#2d3748",inspectLine:"#4a5568",inspectProps:"#cbd5e0",fractured:"#f6e05e",explicit:"#bee3f8",
  modOn:"#2d3748",modOnText:"#ffffff",modOnBorder:"#2d3748",modOff:"#2d3748",modOffText:"#a0aec0",modOffBorder:"#2d3748",
  checkOff:"#a0aec0",tagOff:"#cbd5e0",range:"#90cdf4",rangeOff:"#a0aec0",unmatched:"#a0aec0",
  step:"#1a202c",stepText:"#cbd5e0",stepBorder:"#1a202c",
  focus:"#2b6cb0",focusText:"#ffffff",focusRing:"#ffffff",
};

/** Black and gold like the item windows in the game: blue modifiers, gold fractured ones. */
const PATH_OF_EXILE:Colors={
  panel:"#0b0906",text:"#efe6d2",title:"#ffffff",accent:"#d9b66a",accentStrong:"#d9b66a",muted:"#b3a587",
  box:"#14100a",boxBorder:"#5b4a2a",summary:"#211a0f",summaryText:"#b3a587",line:"#4a3c22",quoteText:"#b3a587",
  warnBg:"#3b2a0a",warn:"#ffd487",errorBg:"#3b1410",error:"#ff9b8f",coinName:"#e0d2b2",
  chip:"#1b150c",chipText:"#d8c9a6",chipBorder:"#6b5730",chipOn:"#4a3713",chipOnText:"#ffe9b8",searchDirty:"#3f6b2a",
  listing:"#1b150c",listingBorder:"#5b4a2a",listingText:"#b3a587",listingOn:"#4a3713",highlight:"#ffce6b",hint:"#b3a587",
  inspect:"#0b0906",inspectLine:"#4a3c22",inspectProps:"#e0d2b2",fractured:"#d9bd7c",explicit:"#a3a3ff",
  modOn:"#1c1710",modOnText:"#a3a3ff",modOnBorder:"#a98745",modOff:"#0e0b07",modOffText:"#9a8e78",modOffBorder:"#352b1a",
  checkOff:"#9a8e78",tagOff:"#9a8e78",range:"#d8c9a6",rangeOff:"#9a8e78",unmatched:"#b3a587",
  step:"#1b150c",stepText:"#e0d2b2",stepBorder:"#5b4a2a",
  focus:"#f0c869",focusText:"#1a1206",focusRing:"#fff6df",
};

export const COLORS:Record<StyleId,Colors>={
  "exiledeck":DEFAULT_COLORS,
  "exiled-exchange":EXILED_EXCHANGE,
  "path-of-exile":PATH_OF_EXILE,
};

/** Item name colors by rarity; the original look keeps every name white. */
export const RARITY_COLORS:Partial<Record<StyleId,Record<string,string>>>={
  "exiled-exchange":{normal:"#e2e8f0",magic:"#a5b4ff",rare:"#ffff77",unique:"#f0a468"},
  "path-of-exile":{normal:"#c8c8c8",magic:"#a3a3ff",rare:"#ffff77",unique:"#e08a4a"},
};

/** Colors for inline styles. Outside of a styled overlay they fall back to the original look. */
export const C=Object.fromEntries(
  Object.entries(DEFAULT_COLORS).map(([name,value])=>[name,`var(--ed-${name},${value})`])
) as Colors;

const BASE_CSS=`
/* Steam draws a 660px dialog frame with its own padding; the overlay replaces it and uses the whole width. */
.exiledeck-modal-area { padding: 8px !important; }
.exiledeck-modal {
  width: 100% !important;
  max-width: 960px !important;
  padding: 0 !important;
  border: 0 !important;
  background: none !important;
}
.exiledeck-btn {
  transition: box-shadow 0.08s ease, border-color 0.08s ease, background 0.08s ease !important;
}
.exiledeck-chip {
  width: auto !important;
  min-width: 0 !important;
  flex: 0 0 auto !important;
}
.exiledeck-btn.gpfocus,
.exiledeck-btn:focus,
.exiledeck-btn.gpfocuswithin {
  outline: 2px solid ${C.focusRing} !important;
  outline-offset: 1px !important;
  box-shadow: 0 0 0 3px var(--ed-focusGlow,rgba(255, 206, 107, 0.35)) !important;
  background: ${C.focus} !important;
  color: ${C.focusText} !important;
  border-color: ${C.focusRing} !important;
  position: relative !important;
  z-index: 2 !important;
}
`;

// Inline styles of the overlay can only be overridden with !important.
// Buttons are styled through :not(.gpfocus):not(:focus), so the focus above always wins.
const IDLE=":not(.gpfocus):not(:focus):not(.gpfocuswithin)";
// Dimmed labels inside a button have inline colors of their own, which are unreadable on the focus color.
const STATE_CSS=`
.exiledeck-btn:is(.gpfocus,:focus) span { color: ${C.focusText} !important; }
.exiledeck-search:disabled { opacity: 0.6; }
`;
const SHAPE_CSS:Record<StyleId,string>={
  "exiledeck":"",
  "exiled-exchange":`
.exiledeck-overlay { --ed-focusGlow: #4299e1; border-left: 0 !important; border-radius: 0 !important; }
.exiledeck-search { border-radius: 4px !important; }
.exiledeck-search${IDLE} { background: #4a5568 !important; border: 1px solid #a0aec0 !important; }
.exiledeck-search.exiledeck-dirty${IDLE} { background: ${C.searchDirty} !important; }
.exiledeck-listing { border-radius: 0 !important; }
.exiledeck-listing:nth-child(odd)${IDLE}:not(.exiledeck-selected) { background: #353f52 !important; border-color: #353f52 !important; }
.exiledeck-row { border-bottom: 1px solid #4a5568; padding-bottom: 3px; }
.exiledeck-tag { border-radius: 4px; padding: 0 4px; background: #4a5568; color: #edf2f7 !important; }
.exiledeck-overlay .exiledeck-btn .exiledeck-tag.exiledeck-fractured { background: #f6e05e; color: #000000 !important; }
`,
  "path-of-exile":`
.exiledeck-overlay {
  --ed-focusGlow: #e6a93a; border: 1px solid #a98745 !important; border-radius: 0 !important;
  box-shadow: inset 0 0 0 2px #0b0906, inset 0 0 0 3px #4a3c22;
}
.exiledeck-head { margin: -5px -9px 6px !important; padding: 5px 9px; background: linear-gradient(90deg, #3a2c12, #1a130a 75%); border-bottom: 1px solid #a98745; }
.exiledeck-name { font-variant: small-caps; letter-spacing: 0.5px; font-size: 18px !important; line-height: 20px; }
.exiledeck-overlay .exiledeck-btn, .exiledeck-box, .exiledeck-box div { border-radius: 0 !important; }
.exiledeck-search${IDLE} { background: #6b4d16 !important; color: #fff3d6 !important; border: 1px solid #d9b66a !important; }
.exiledeck-search.exiledeck-dirty${IDLE} { background: ${C.searchDirty} !important; }
.exiledeck-row-on .exiledeck-tag { color: #c9b98f !important; }
.exiledeck-row-on .exiledeck-fractured, .exiledeck-row-on .exiledeck-fractured + span { color: #d9bd7c !important; }
`,
};

/** Style sheet for one overlay: the shared button rules plus the colors and shapes of the style. */
export function styleCss(id:StyleId):string{
  if(id==="exiledeck")return BASE_CSS;
  const vars=Object.entries(COLORS[id]).map(([name,value])=>`--ed-${name}:${value};`).join("");
  const rarity=Object.entries(RARITY_COLORS[id]||{}).map(([name,value])=>`.exiledeck-name.exiledeck-${name} { color: ${value} !important; }`).join("\n");
  return `.exiledeck-overlay { ${vars} }\n${BASE_CSS}${SHAPE_CSS[id]}${rarity}${STATE_CSS}`;
}

/** Unknown or missing values give the default, e.g. after a style was removed. */
export function parseStyle(stored:string|null):StyleId{
  return STYLE_OPTIONS.find(o=>o.data===stored)?.data??"exiledeck";
}

const styleKey="ExileDeck.overlayStyle";
export function overlayStyle():StyleId{return parseStyle(localStorage.getItem(styleKey))}
export function saveOverlayStyle(id:StyleId){localStorage.setItem(styleKey,id)}
