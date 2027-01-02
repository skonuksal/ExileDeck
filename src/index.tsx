import {scan} from "./runes/scan";
import {findList} from "./runes/rows";
import {ocrLines,warmOcr} from "./waystone/ocr";
import {locateByGeometry, GeometryResult} from "./waystone/geometry";
import {addEventListener, removeEventListener, callable, definePlugin, useQuickAccessVisible} from "@decky/api";
import {
  PanelSection,
  PanelSectionRow as Row,
  ButtonItem,
  DropdownItem,
  ToggleField,
  TextField,
  Focusable,
  DialogButton,
  DialogButtonPrimary,
  ModalRoot,
  showModal,
  staticClasses,
} from "@decky/ui";
import {useEffect, useState} from "react";
import {isRangeMod,rangeQueryMin,rangeScaleForMin,nudgeScale,rangeText,scaledRange} from "./ranges";
import {FaCoins} from "react-icons/fa";
import {FracturedToggle} from "./fractured/FracturedToggle";
import {TradeLinkButton,closeTradeLink} from "./trade/TradeLink";
import type {TradeSearch} from "./trade/link";

type Mod={id:string,label:string,roll:number|null,min:number|null,kind?:string,fractured_id?:string,fractured_share?:number,tier?:number,tiers?:number[],parts?:string,affix?:string,lo?:number,hi?:number,variable?:boolean,roll_lo?:number,roll_hi?:number,range_text?:string,tier_min?:number,tier_range?:[number,number]};
/** Minimum setting: a percentage of the roll, or the lower end of the mod's tier (at least 80% of the roll). */
type Percent=number|"tier";
type Extra={id:string,label:string,roll:number|null,min:number|null,kind:"pseudo"|"property",sources?:string[],default?:boolean,group?:string,current?:number,potential?:number,scales?:boolean,exact?:boolean,tier_min?:number,exceptional?:boolean};
type Gear={name:string,base:string,rarity:string,category?:string,category_label?:string,ilvl?:number,ilvl_min?:number,corrupted?:boolean,mods:Mod[],unmatched?:string[],extras?:Extra[],quality?:number,quality_potential?:boolean,sockets?:number,potential_sockets?:number,unidentified?:boolean,advanced?:boolean,stack?:number,stack_max?:number};
type ExtraOpts={pseudo:boolean,potential_quality:boolean,potential_sockets:boolean};
type Coin={code:string,name:string,icon?:string,icon_path?:string};
type Quote=Coin & {amount:string,low?:string,high?:string,count?:number};
type Listing=Coin & {
  amount:string,
  age:string,
  item_name?:string,
  base?:string,
  ilvl?:number,
  corrupted?:boolean,
  sockets?:number,
  props?:string[],
  implicits?:string[],
  runes?:string[],
  fractured?:string[],
  explicits?:string[],
  count?:number,
};
/** Trade site names: securable = Instant Buyout, available = Instant Buyout and In Person. */
type SellerStatus="securable"|"available"|"any";
type SearchFilters={match_base:boolean,use_ilvl:boolean,corrupted:"any"|"true"|"false",status:SellerStatus,percent:Percent,pseudo?:boolean,potential_quality?:boolean,potential_sockets?:boolean,fractured?:string[]};
type SearchPayload=SearchFilters & {mods:string[]|Record<string,number|null>,props?:Record<string,number|null>,unique?:string};
type AutoPayload={mods:string[],tier_default:boolean,instant_only:boolean,auto_retry:boolean,unique?:string};
type StackValue={have:number,full?:number,rows:(Coin&{have:string,full?:string})[]};
type Reply={search?:TradeSearch|null,checkedAt?:string,choose?:string[],identified_as?:string,price_fixed?:boolean,stack?:StackValue,quotes?:Quote[],listings?:Listing[],total?:string|null,sample?:number,details?:string[],gems?:string[],match?:string,scope?:string,filters?:SearchFilters,bounds?:Record<string,number|null>,attempts?:number,automatic?:boolean,warning?:string,error?:string,leagues?:string[],item?:Gear,raw?:string,source?:string,rows?:string[]};

const query=callable<[string,string,string,string[]|SearchPayload|AutoPayload],Reply>("query");
const setHotkeyBackend=callable<[string],string>("set_hotkey");
const setRuneHotkeyBackend=callable<[string],string>("set_rune_hotkey");
const setChatHotkeysBackend=callable<[Record<string,string>],Record<string,string>>("set_chat_hotkeys");
const key="ExileDeck.league";
const modeKey="ExileDeck.runeshape";
const hotkeyKey="ExileDeck.hotkey";
const runeHotkeyKey="ExileDeck.runeHotkey";
const chatHotkeysKey="ExileDeck.chatHotkeys";
const tierDefaultKey="ExileDeck.tierDefault";
const instantOnlyKey="ExileDeck.instantOnly";
const autoRetryKey="ExileDeck.autoRetry";
type History={enabled:boolean,last:string,history:{name:string,stack:number,price:string,coin?:Coin,best:boolean}[]};
const setUiBusy=callable<[boolean,number|undefined],boolean>("set_ui_busy");
const uiIsCurrent=callable<[number|undefined],boolean>("ui_is_current");
const showQuote=callable<[Gear,Reply,string,number|undefined],void>("show_quote");
const hideOverlay=callable<[],void>("hide_overlay");
const setOverlayOpen=callable<[boolean],boolean>("set_overlay_open");
const show=callable<[string,string,number|undefined],void>("show");
const settings=callable<[boolean|null],History>("settings");
const chunk=callable<[number,number],string>("chunk");
const assetChunk=callable<[string,number],string>("asset_chunk");
const rewards=callable<[number,Awaited<ReturnType<typeof scan>>,string,number|undefined],void>("rewards");
const runeContext=callable<[number,number|undefined],{waystone:boolean,stale?:boolean}>("rune_context");
type ErrorReport={version?:string,timestamp?:string,action?:string,league?:string,error?:string,http_status?:number|null,api_body?:string,query_json?:string,recovery_steps?:string[],item_text?:string,log_path?:string};
const waystoneMarks=callable<[number,unknown[],string[],number|undefined,(GeometryResult|null)?],boolean>("waystone_marks");
const getLastError=callable<[],ErrorReport>("get_last_error");
const copyLastError=callable<[],{ok?:boolean,copied?:boolean,text?:string,path?:string}>("copy_last_error");
const setWaystoneOff=callable<[string[]],string[]>("set_waystone_off");
const APP_VERSION="1.3.1-beta.1";
const dangerKey="ExileDeck.waystoneOff";

// Waystone danger list. Defaults start from Exiled Exchange 2's map-check defaults; all on by default.
const WAYSTONE_DANGERS:[string,string,"deadly"|"warning"][]=[
  ["reflect_phys","Monsters reflect #% of Physical Damage","deadly"],
  ["reflect_ele","Monsters reflect #% of Elemental Damage","deadly"],
  ["max_res","#% maximum Player Resistances","warning"],
  ["no_damage","Players and their Minions deal no damage for 3 out of every 10 seconds","deadly"],
  ["ele_weakness","Players are periodically Cursed with Elemental Weakness","warning"],
  ["temporal","Players are periodically Cursed with Temporal Chains","warning"],
  ["enfeeble","Players are periodically Cursed with Enfeeble","warning"],
  ["recovery","Players have #% less Recovery Rate of Life and Energy Shield","warning"],
  ["cooldown","Players have #% less Cooldown Recovery Rate","warning"],
  ["flasks","Players gain #% reduced Flask Charges","warning"],
  ["ignited","Area has patches of Ignited Ground","warning"],
  ["extra_chaos","Monsters deal #% of Damage as Extra Chaos","warning"],
  ["crit","Monsters have #% increased Critical Hit Chance","warning"],
  ["speed","Monsters have #% increased Attack, Cast and Movement Speed","warning"],
  ["penetration","Monster Damage Penetrates #% Elemental Resistances","warning"],
];

function dangerOff():string[]{
  try{const v=JSON.parse(localStorage.getItem(dangerKey)||"[]");return Array.isArray(v)?v.filter(x=>typeof x==="string"):[]}catch{return []}
}

const HOTKEY_OPTIONS=[
  {label:"F9 (Recommended)",data:"F9"},
  {label:"F10",data:"F10"},
  {label:"F11",data:"F11"},
  {label:"F7",data:"F7"},
  {label:"F6",data:"F6"},
  {label:"F8 (Legacy)",data:"F8"},
];

const RUNE_HOTKEY_OPTIONS=[
  {label:"F10 (Recommended)",data:"F10"},
  {label:"F11",data:"F11"},
  {label:"F7",data:"F7"},
  {label:"F6",data:"F6"},
  {label:"F8",data:"F8"},
];

// Same commands as CHAT_COMMANDS in main.py. All off by default.
const CHAT_COMMANDS:[string,string][]=[
  ["/hideout","Travel to your hideout"],
  ["/exit","Exit to character selection"],
  ["/leave","Leave the party"],
  ["/guild","Travel to your guild hideout"],
  ["/remaining","Show the monsters remaining"],
  ["/reset_xp","Reset the experience per hour counter"],
];

const CHAT_HOTKEY_OPTIONS=[{label:"Off",data:""},...["F5","F6","F7","F8","F9","F10","F11"].map(k=>({label:k,data:k}))];

let activeFrame=0;
let activeModal:{Close:()=>void}|null=null;

function getStored(newKey:string,oldKey:string){
  return localStorage.getItem(newKey) ?? localStorage.getItem(oldKey) ?? "";
}

/** Saved setting: price checks start at the tier minimum (on by default) or at 80%. */
function tierDefault(){return localStorage.getItem(tierDefaultKey)!=="false"}

/** Saved setting: only price against instant-buyout listings (on by default). */
function instantOnly(){return localStorage.getItem(instantOnlyKey)!=="false"}

/** Saved setting: Auto searches again with fewer filters when nothing is found (on by default). */
function autoRetry(){return localStorage.getItem(autoRetryKey)!=="false"}

function sellerStatus(includeOffline:boolean):SellerStatus{
  return includeOffline?"any":instantOnly()?"securable":"available";
}

function getHotkey(){
  const saved=localStorage.getItem(hotkeyKey)||"F9";
  return HOTKEY_OPTIONS.some(o=>o.data===saved)?saved:"F9";
}

function getRuneHotkey(){
  const saved=localStorage.getItem(runeHotkeyKey)||"F10";
  const key=RUNE_HOTKEY_OPTIONS.some(o=>o.data===saved)?saved:"F10";
  // Never share a key with the price check: fall back to F10, or F11 if the price check uses F10.
  if(key===getHotkey())return getHotkey()==="F10"?"F11":"F10";
  return key;
}

function getChatHotkeys():Record<string,string>{
  const used=[getHotkey(),getRuneHotkey()];
  const keys:Record<string,string>={};
  try{
    const saved=JSON.parse(localStorage.getItem(chatHotkeysKey)||"{}");
    for(const [command] of CHAT_COMMANDS){
      const k=saved?.[command];
      if(!k||used.includes(k)||!CHAT_HOTKEY_OPTIONS.some(o=>o.data===k))continue;
      keys[command]=k;
      used.push(k);
    }
  }catch{}
  return keys;
}

function calcMin(roll:number|null,percent:number){
  if(roll===null||percent<=0)return null;
  if(roll<1)return Math.round(roll*percent)/100;
  return Math.max(1,Math.floor(roll*percent/100));
}

function isUniqueRoll(m:Mod){
  return !!m.variable && typeof m.roll_lo==="number" && typeof m.roll_hi==="number" && m.roll!==null;
}

/** Default minimum for a variable unique roll: Min % of the roll's position inside its range. */
function uniqueMin(m:Mod,percent:number):number|null{
  if(m.roll===null||percent<=0)return null;
  const lo=Math.min(m.roll_lo!,m.roll_hi!);
  let v=lo+(m.roll-lo)*percent/100;
  v=Math.max(lo,Math.min(m.roll,v));
  if(m.roll<1)return Math.round(v*100)/100;
  return Math.floor(v+1e-9);
}

/** Percentage for everything without a tier, such as item properties. */
function plainPercent(percent:Percent){return percent==="tier"?80:percent}

function hasTierMin(item?:Gear){return !!item?.mods.some(m=>m.tier_min!==undefined)}

function percentLabel(percent:Percent,any:string){
  return percent==="tier"?"Tier min":percent>0?percent+"%":any;
}

/** Setting to show after a search; a base-only search (0%) goes back to the item's default. */
function searchedPercent(f:SearchFilters|undefined,item?:Gear):Percent{
  if(f && (f.percent==="tier" || f.percent>0))return f.percent;
  return tierDefault() && hasTierMin(item)?"tier":80;
}

function defaultModMin(m:Mod,setting:Percent):number|null{
  if(setting==="tier" && m.tier_min!==undefined)return m.tier_min;
  const percent=plainPercent(setting);
  if(isRangeMod(m))return rangeQueryMin(m.lo!,m.hi!,percent);
  if(isUniqueRoll(m))return uniqueMin(m,percent);
  return calcMin(m.roll,percent);
}

/** Scale (%) behind the default "X to Y" minimum. */
function defaultRangeScale(m:Mod,setting:Percent):number|null{
  const percent=plainPercent(setting);
  if(setting==="tier" && m.tier_min!==undefined)return rangeScaleForMin(m.lo!,m.hi!,m.tier_min,percent);
  return percent>0?percent:null;
}

/** "X to Y" shown for a minimum: the tier's own lower ends, otherwise the scaled roll. */
function shownRange(m:Mod,scale:number,min:number|null|undefined):[number,number]{
  return m.tier_range && min===m.tier_min ? m.tier_range : scaledRange(m.lo!,m.hi!,scale);
}

function stepSize(roll:number){
  if(roll<1)return 0.1;
  if(roll<=15)return 1;
  if(roll<=60)return 5;
  return Math.max(5,Math.round(roll*0.1));
}

const SOCKET_ID="equipment.rune_sockets";

function extraRoll(e:Extra,o:ExtraOpts):number|null{
  if(e.kind!=="property")return e.roll;
  if(e.id===SOCKET_ID)return o.potential_sockets?(e.potential??e.current??0):(e.current??0);
  if(o.potential_quality && e.scales)return e.potential??e.roll;
  return e.current??e.roll;
}

function extraLabel(e:Extra,o:ExtraOpts){
  if(e.kind!=="property")return e.label;
  const roll=extraRoll(e,o);
  if(e.id===SOCKET_ID){
    return o.potential_sockets && (e.potential??0)!==(e.current??0)
      ? `Augment Sockets: ${roll} (potential, now ${e.current??0})` : `Augment Sockets: ${e.current??0}`;
  }
  const name=e.label.split(":")[0];
  const at20=o.potential_quality && e.scales && roll!==e.current;
  return e.exact?e.label:`${name}: ${roll}${at20?` (at 20% quality, now ${e.current})`:""}`;
}

function hasPseudo(item:Gear){return !!item.extras?.some(e=>e.kind==="pseudo")}
function canPotentialSockets(item:Gear){return (item.potential_sockets??0)>(item.sockets??0)}

function modPrefix(m:Mod){
  if(m.kind && m.kind!=="explicit")return "["+m.kind.slice(0,3).toUpperCase()+"] ";
  if(m.tiers)return "["+m.tiers.map(t=>"T"+t).join("+")+"] ";
  if(m.tier)return "[T"+m.tier+"] ";
  return "";
}

/** A mod found on several affixes shows its sources, e.g. "251% increased Physical Damage (173 + 78)". */
function modLabel(m:Mod){return m.parts?`${m.label} (${m.parts})`:m.label}

async function loadBackendAsset(name:"core.js"|"eng.bin"){
  const pieces:Uint8Array[]=[];
  let total=0;
  for(let offset=0;;){
    const encoded=await assetChunk(name,offset);
    if(!encoded)break;
    const part=Uint8Array.from(atob(encoded),ch=>ch.charCodeAt(0));
    pieces.push(part);
    total+=part.length;
    offset+=part.length;
    if(part.length<262144)break;
  }
  const out=new Uint8Array(total);
  let pos=0;
  for(const p of pieces){out.set(p,pos);pos+=p.length;}
  return out;
}

async function framePixels(blob:Blob){
  const image=await createImageBitmap(blob);
  const canvas=document.createElement("canvas");
  canvas.width=image.width;canvas.height=image.height;
  const ctx=canvas.getContext("2d")!;
  ctx.drawImage(image,0,0);image.close();
  return ctx.getImageData(0,0,canvas.width,canvas.height);
}

async function waystoneOcr(serial:number,size:number,generation?:number,cx=0.5,cy=0.5,modCount=0){
  activeFrame=serial;
  try{
    const pieces:Uint8Array[]=[];
    for(let offset=0;offset<size;){
      const encoded=await chunk(serial,offset);
      if(!encoded||serial!==activeFrame)return;
      const part=Uint8Array.from(atob(encoded),ch=>ch.charCodeAt(0));
      pieces.push(part);
      offset+=part.length;
    }
    const blob=new Blob(pieces as BlobPart[]);
    const pixels=await framePixels(blob);
    // Geometry-first (~1-8ms on 1 core): locate mod rows by horizontal projection without OCR.
    const geo=modCount>0 ? locateByGeometry(pixels,modCount,[cx,cy]) : null;
    if(geo){
      if(serial===activeFrame && await stillCurrent(generation)){
        await waystoneMarks(serial,[],dangerOff(),generation,geo);
      }
      return;
    }
    // Silent OCR fallback only when geometry row count does not match.
    let lines:unknown[]=[];
    try{
      lines=await ocrLines(pixels,loadBackendAsset,[cx,cy],1500);
    }catch{
      lines=[];
    }
    if(serial===activeFrame && await stillCurrent(generation)){
      await waystoneMarks(serial,lines,dangerOff(),generation,null);
    }
  }catch{
    if(serial===activeFrame && await stillCurrent(generation)){
      await waystoneMarks(serial,[],dangerOff(),generation,null);
    }
  }finally{
    reportBusy(false,generation);
  }
}

async function screenshot(serial:number,size:number,generation?:number){
  activeFrame=serial;
  reportBusy(true,generation);
  try{
    const pieces:Uint8Array[]=[];
    for(let offset=0;offset<size;){
      const encoded=await chunk(serial,offset);
      if(!encoded||serial!==activeFrame)return;
      const part=Uint8Array.from(atob(encoded),ch=>ch.charCodeAt(0));
      pieces.push(part);
      offset+=part.length;
    }
    const blob=new Blob(pieces as BlobPart[]);
    const pixels=await framePixels(blob);
    // F10 is context-aware: the Runeshape reward list wins; otherwise a hovered Waystone gets the danger check.
    const runeshape=findList(pixels).rows.length>0;
    if(runeshape){
      const rows=await scan(blob,loadBackendAsset);
      if(serial===activeFrame && await stillCurrent(generation))await rewards(serial,rows,getStored(key,"DeckQuote.league"),generation);
      return;
    }
    const ctxInfo=await runeContext(serial,generation);
    if(serial!==activeFrame || !await stillCurrent(generation))return;
    if(!ctxInfo.waystone){
      if(!ctxInfo.stale)await rewards(serial,[],getStored(key,"DeckQuote.league"),generation);
      return;
    }
    let lines:unknown[]=[];
    try{
      lines=await ocrLines(pixels,loadBackendAsset);
    }catch{
      // Fall back to the compact danger card if local OCR fails or times out.
      lines=[];
    }
    if(serial===activeFrame && await stillCurrent(generation))await waystoneMarks(serial,lines,dangerOff(),generation);
  }catch(e){
    if(serial===activeFrame && await stillCurrent(generation))await show("Runeshape",e instanceof Error?e.message:"Scan failed.",generation);
  }finally{
    reportBusy(false,generation);
  }
}

function reportBusy(busy:boolean,generation?:number){
  void setUiBusy(busy,generation).catch(()=>{});
}

async function stillCurrent(generation?:number){
  if(generation===undefined || generation===null)return true;
  try{return await uiIsCurrent(generation)}catch{return true}
}

async function autoPrice(raw:string,league:string){
  const result=await query("auto",raw,league,{mods:[],tier_default:tierDefault(),instant_only:instantOnly(),auto_retry:autoRetry()});
  result.checkedAt=new Date().toLocaleTimeString("en-GB",{hour:"2-digit",minute:"2-digit"});
  return result;
}

let latest="";
let lastQuote:{raw:string,league:string,result:Reply}|undefined;
let running=false;
let activeGeneration:number|undefined;

function CoinIcon({coin,size=24}:{coin:Coin,size?:number}){
  const [failed,setFailed]=useState(false);
  useEffect(()=>{setFailed(false)},[coin.icon]);
  const color=({ex:"#ffce6b",div:"#d4c4ff",c:"#9cdbff"} as Record<string,string>)[coin.code]||"#78decc";
  if(coin.icon && !failed){
    return <img
      src={coin.icon}
      alt={coin.name}
      onError={()=>setFailed(true)}
      style={{width:size,height:size,objectFit:"contain",verticalAlign:"middle",flexShrink:0}}
    />;
  }
  return <span style={{
    display:"inline-flex",alignItems:"center",justifyContent:"center",
    width:size,height:size,borderRadius:"50%",border:"1px solid "+color,
    color,fontSize:Math.max(9,Math.round(size*(coin.code.length>3?0.36:0.46))),fontWeight:700,flexShrink:0
  }}>{coin.code}</span>;
}

function Amount({coin,amount,size=26,showName=true}:{coin:Coin,amount:string,size?:number,showName?:boolean}){
  return <span style={{display:"inline-flex",alignItems:"center",gap:6,fontWeight:600}}>
    <span>{amount}</span>
    <CoinIcon coin={coin} size={size}/>
    {showName && <span style={{fontSize:13,color:"#c7d9e3",fontWeight:400}}>{coin.name}</span>}
  </span>;
}

const PERCENT_STEPS:Percent[]=[100,90,80,70,60,0];
const CORRUPTED_STEPS:("any"|"false"|"true")[]=["any","false","true"];

function PriceOverlayModal({
  item,
  raw,
  league,
  initialResult,
  closeModal,
}:{
  item:Gear,
  raw:string,
  league:string,
  initialResult:Reply,
  closeModal?:()=>void,
}){
  const [result,setResult]=useState<Reply>(initialResult);
  const [pickedUnique,setPickedUnique]=useState<string|undefined>(initialResult.identified_as);
  const [busy,setBusy]=useState(false);
  const [percent,setPercent]=useState<Percent>(()=>searchedPercent(initialResult.filters,item));
  const [matchBase,setMatchBase]=useState<boolean>(initialResult.filters ? initialResult.filters.match_base : !item.category);
  const [useIlvl,setUseIlvl]=useState<boolean>(Boolean(initialResult.filters?.use_ilvl));
  const [corrupted,setCorrupted]=useState<"any"|"true"|"false">(initialResult.filters?.corrupted || "any");
  const [includeOffline,setIncludeOffline]=useState<boolean>(initialResult.filters?.status==="any");
  const [selectedMods,setSelectedMods]=useState<Record<string,number|null>>(()=>{
    const init:Record<string,number|null>={};
    const b=initialResult.bounds||{};
    for(const m of item.mods){
      if(Object.prototype.hasOwnProperty.call(b,m.id)){
        init[m.id]=b[m.id];
      }
    }
    return init;
  });
  // Ids of fractured mods that are searched as fractured only; the others match any roll.
  const [fracturedOnly,setFracturedOnly]=useState<string[]>(initialResult.filters?.fractured||[]);
  const [dirty,setDirty]=useState(false);
  // Scale (%) of the shown "X to Y" minimum for two-value mods; null = Any.
  const [rangeScales,setRangeScales]=useState<Record<string,number|null>>(()=>{
    const init:Record<string,number|null>={};
    const b=initialResult.bounds||{};
    const pct=plainPercent(searchedPercent(initialResult.filters,item));
    for(const m of item.mods){
      if(isRangeMod(m) && Object.prototype.hasOwnProperty.call(b,m.id))init[m.id]=rangeScaleForMin(m.lo!,m.hi!,b[m.id],pct);
    }
    return init;
  });
  const [inspectIdx,setInspectIdx]=useState<number|null>(null);
  const extras=item.extras||[];
  const [extraOpts,setExtraOpts]=useState<ExtraOpts>({
    pseudo:initialResult.filters?.pseudo!==false,
    potential_quality:initialResult.filters?.potential_quality!==false,
    potential_sockets:Boolean(initialResult.filters?.potential_sockets),
  });
  const [selectedExtras,setSelectedExtras]=useState<Record<string,number|null>>(()=>{
    const init:Record<string,number|null>={};
    const b=initialResult.bounds||{};
    for(const e of item.extras||[]){
      if(Object.prototype.hasOwnProperty.call(b,e.id))init[e.id]=b[e.id];
    }
    return init;
  });

  const coveredSources=new Set<string>();
  if(extraOpts.pseudo){
    for(const e of extras){
      if(e.kind==="pseudo" && Object.prototype.hasOwnProperty.call(selectedExtras,e.id)){
        for(const src of e.sources||[])coveredSources.add(src);
      }
    }
  }
  const activeIds=[...Object.keys(selectedMods).filter(id=>!coveredSources.has(id)),...Object.keys(selectedExtras)];
  // activeIds also holds item properties, so the modifier list needs its own count.
  const activeMods=item.mods.filter(m=>!coveredSources.has(m.id) && Object.prototype.hasOwnProperty.call(selectedMods,m.id));
  const allModsOn=item.mods.every(m=>coveredSources.has(m.id) || activeMods.includes(m));
  const isGear=item.rarity!=="Currency" && item.rarity!=="Gem";

  function applyPercent(nextPct:Percent){
    setPercent(nextPct);
    setRangeScales(prev=>{
      const updated:Record<string,number|null>={};
      for(const m of item.mods){
        if(Object.prototype.hasOwnProperty.call(prev,m.id))updated[m.id]=defaultRangeScale(m,nextPct);
      }
      return updated;
    });
    setSelectedExtras(prev=>{
      const updated:Record<string,number|null>={};
      for(const e of extras){
        if(Object.prototype.hasOwnProperty.call(prev,e.id))updated[e.id]=extraMin(e,extraOpts,nextPct);
      }
      return updated;
    });
    setSelectedMods(prev=>{
      const updated:Record<string,number|null>={};
      for(const m of item.mods){
        if(Object.prototype.hasOwnProperty.call(prev,m.id)){
          updated[m.id]=defaultModMin(m,nextPct);
        }
      }
      return updated;
    });
    setDirty(true);
  }

  function toggleMod(m:Mod){
    setSelectedMods(prev=>{
      const next={...prev};
      if(Object.prototype.hasOwnProperty.call(next,m.id)){
        delete next[m.id];
      }else{
        next[m.id]=defaultModMin(m,percent);
      }
      return next;
    });
    if(isRangeMod(m)){
      setRangeScales(prev=>{
        const next={...prev};
        if(Object.prototype.hasOwnProperty.call(selectedMods,m.id))delete next[m.id];
        else next[m.id]=defaultRangeScale(m,percent);
        return next;
      });
    }
    setDirty(true);
  }

  function toggleFractured(m:Mod){
    setFracturedOnly(prev=>prev.includes(m.id)?prev.filter(id=>id!==m.id):[...prev,m.id]);
    setDirty(true);
  }

  function nudgeMod(m:Mod,dir:-1|1){
    const roll=m.roll;
    if(roll===null)return;
    if(isRangeMod(m)){
      const cur=Object.prototype.hasOwnProperty.call(rangeScales,m.id)?rangeScales[m.id]:(defaultRangeScale(m,percent)??80);
      const next=nudgeScale(cur,dir);
      setRangeScales(prev=>({...prev,[m.id]:next}));
      setSelectedMods(prev=>({...prev,[m.id]:rangeQueryMin(m.lo!,m.hi!,next)}));
      setDirty(true);
      return;
    }
    const step=stepSize(roll);
    setSelectedMods(prev=>{
      const cur=prev[m.id];
      const base=cur===null||cur===undefined ? (calcMin(roll,80) ?? roll) : cur;
      let nextVal=dir>0 ? base+step : base-step;
      if(roll<1){
        nextVal=Math.max(0,Math.min(roll,Math.round(nextVal*100)/100));
      }else{
        nextVal=Math.max(0,Math.min(roll,Math.round(nextVal)));
      }
      return {...prev,[m.id]:nextVal<=0?null:nextVal};
    });
    setDirty(true);
  }

  function extraMin(e:Extra,o:ExtraOpts,pct:Percent){
    if(e.id===SOCKET_ID||e.exact)return extraRoll(e,o);
    if(pct==="tier" && e.tier_min!==undefined)return e.tier_min;
    return calcMin(extraRoll(e,o),plainPercent(pct));
  }

  function toggleExtra(e:Extra){
    setSelectedExtras(prev=>{
      const next={...prev};
      if(Object.prototype.hasOwnProperty.call(next,e.id))delete next[e.id];
      else next[e.id]=extraMin(e,extraOpts,percent);
      return next;
    });
    setDirty(true);
  }

  function nudgeExtra(e:Extra,dir:-1|1){
    const roll=extraRoll(e,extraOpts);
    if(roll===null||e.id===SOCKET_ID)return;
    const step=e.exact?1:stepSize(roll);
    setSelectedExtras(prev=>{
      const cur=prev[e.id];
      const base=cur===null||cur===undefined ? (calcMin(roll,80) ?? roll) : cur;
      let nextVal=dir>0 ? base+step : base-step;
      nextVal=Math.max(e.exact?1:0,Math.min(roll,Math.round(nextVal*10)/10));
      return {...prev,[e.id]:nextVal<=0?null:nextVal};
    });
    setDirty(true);
  }

  function changeExtraOpts(patch:Partial<ExtraOpts>){
    const next={...extraOpts,...patch};
    setExtraOpts(next);
    setSelectedExtras(prev=>{
      const updated:Record<string,number|null>={...prev};
      for(const e of extras){
        if(!Object.prototype.hasOwnProperty.call(updated,e.id))continue;
        if(e.kind==="pseudo" && patch.pseudo===false){delete updated[e.id];continue}
        updated[e.id]=extraMin(e,next,percent);
      }
      if(patch.pseudo===true){
        for(const e of extras){
          if(e.kind==="pseudo" && e.default)updated[e.id]=extraMin(e,next,percent);
        }
      }
      if(patch.potential_sockets!==undefined){
        const sock=extras.find(e=>e.id===SOCKET_ID);
        if(sock){
          if(patch.potential_sockets)updated[SOCKET_ID]=sock.potential??0;
          else if((sock.current??0)>0)updated[SOCKET_ID]=sock.current??0;
          else delete updated[SOCKET_ID];
        }
      }
      return updated;
    });
    if(patch.pseudo===false){
      setSelectedMods(prev=>{
        const out={...prev};
        for(const e of extras){
          if(e.kind!=="pseudo" || !Object.prototype.hasOwnProperty.call(selectedExtras,e.id))continue;
          for(const src of e.sources||[]){
            const m=item.mods.find(x=>x.id===src);
            if(m && !Object.prototype.hasOwnProperty.call(out,m.id))out[m.id]=defaultModMin(m,percent);
          }
        }
        return out;
      });
    }
    setDirty(true);
  }

  function selectAll(on:boolean){
    if(!on){
      setSelectedMods({});
      setFracturedOnly([]);
      setRangeScales({});
      setSelectedExtras({});
    }else{
      const ex:Record<string,number|null>={};
      for(const e of extras){
        if(e.kind==="pseudo" ? (extraOpts.pseudo && e.default) : (e.default || (e.id===SOCKET_ID && extraOpts.potential_sockets))){
          ex[e.id]=extraMin(e,extraOpts,percent);
        }
      }
      setSelectedExtras(ex);
      const next:Record<string,number|null>={};
      const scales:Record<string,number|null>={};
      for(const m of item.mods){
        if(isRangeMod(m))scales[m.id]=defaultRangeScale(m,percent);
        next[m.id]=defaultModMin(m,percent);
      }
      setSelectedMods(next);
      setRangeScales(scales);
    }
    setDirty(true);
  }

  async function runManualSearch(){
    if(busy)return;
    setBusy(true);
    try{
      const mods:Record<string,number|null>={};
      for(const id of Object.keys(selectedMods)){
        if(!coveredSources.has(id))mods[id]=selectedMods[id];
      }
      const payload:SearchPayload={
        mods,
        props:selectedExtras,
        pseudo:extraOpts.pseudo,
        potential_quality:extraOpts.potential_quality,
        potential_sockets:extraOpts.potential_sockets,
        percent,
        match_base:matchBase,
        use_ilvl:useIlvl,
        corrupted,
        status:sellerStatus(includeOffline),
        unique:pickedUnique,
        fractured:fracturedOnly.filter(id=>Object.prototype.hasOwnProperty.call(mods,id)),
      };
      const quote=await query("price",raw,league,payload);
      quote.checkedAt=new Date().toLocaleTimeString("en-GB",{hour:"2-digit",minute:"2-digit"});
      if(raw===latest && (quote.quotes?.length || quote.sample!==undefined)){
        lastQuote={raw,league,result:quote};
      }
      setResult(quote);
      setInspectIdx(null);
      setDirty(false);
    }catch{
      setResult({error:"Trade search failed."});
    }finally{
      setBusy(false);
    }
  }

  async function runAutoSearch(){
    if(busy)return;
    setBusy(true);
    try{
      const quote=pickedUnique
        ? await query("auto",raw,league,{mods:[],tier_default:tierDefault(),instant_only:instantOnly(),auto_retry:autoRetry(),unique:pickedUnique})
        : await autoPrice(raw,league);
      if(raw===latest && (quote.quotes?.length || quote.sample!==undefined)){
        lastQuote={raw,league,result:quote};
      }
      setResult(quote);
      setInspectIdx(null);
      const b=quote.bounds||{};
      const next:Record<string,number|null>={};
      for(const m of item.mods){
        if(Object.prototype.hasOwnProperty.call(b,m.id))next[m.id]=b[m.id];
      }
      setSelectedMods(next);
      const autoPct=plainPercent(searchedPercent(quote.filters,item));
      const scales:Record<string,number|null>={};
      for(const m of item.mods){
        if(isRangeMod(m) && Object.prototype.hasOwnProperty.call(next,m.id))scales[m.id]=rangeScaleForMin(m.lo!,m.hi!,next[m.id],autoPct);
      }
      setRangeScales(scales);
      const nx:Record<string,number|null>={};
      for(const e of extras){
        if(Object.prototype.hasOwnProperty.call(b,e.id))nx[e.id]=b[e.id];
      }
      setSelectedExtras(nx);
      const f=quote.filters;
      setExtraOpts({pseudo:f?.pseudo!==false,potential_quality:f?.potential_quality!==false,potential_sockets:Boolean(f?.potential_sockets)});
      setPercent(searchedPercent(f,item));
      setMatchBase(f ? f.match_base : !item.category);
      setUseIlvl(Boolean(f?.use_ilvl));
      setCorrupted(f?.corrupted || "any");
      setIncludeOffline(f?.status==="any");
      setFracturedOnly(f?.fractured||[]);
      setDirty(false);
    }catch{
      setResult({error:"Auto search failed."});
    }finally{
      setBusy(false);
    }
  }

  async function pickUnique(name:string){
    if(busy)return;
    setBusy(true);
    try{
      const quote=await query("auto",raw,league,{mods:[],tier_default:tierDefault(),instant_only:instantOnly(),auto_retry:autoRetry(),unique:name});
      quote.checkedAt=new Date().toLocaleTimeString("en-GB",{hour:"2-digit",minute:"2-digit"});
      setPickedUnique(name);
      setResult(quote);
      const b=quote.bounds||{};
      const next:Record<string,number|null>={};
      for(const m of item.mods){
        if(Object.prototype.hasOwnProperty.call(b,m.id))next[m.id]=b[m.id];
      }
      setSelectedMods(next);
      const nx:Record<string,number|null>={};
      for(const e of extras){
        if(Object.prototype.hasOwnProperty.call(b,e.id))nx[e.id]=b[e.id];
      }
      setSelectedExtras(nx);
      setDirty(false);
    }catch{
      setResult({error:"Trade search failed."});
    }finally{
      setBusy(false);
    }
  }

  const chipStyle=(active:boolean)=>({
    width:"auto",
    flex:"0 0 auto",
    padding:"3px 8px",
    minWidth:0,
    fontSize:11,
    lineHeight:"15px",
    borderRadius:4,
    background:active?"#1f4b57":"#162530",
    color:active?"#8ef0da":"#c4d6e0",
    border:active?"1px solid #64d5bd":"1px solid #2b4250",
  });

  const corruptLabel=corrupted==="any"?"Corrupt: Any":corrupted==="false"?"Clean":"Corrupted";
  const scopePreview=matchBase||!item.category ? item.base : "Any "+(item.category_label||item.base);

  return <ModalRoot className="exiledeck-modal" modalClassName="exiledeck-modal-area" closeModal={closeModal} onCancel={closeModal} bAllowFullSize>
    <style>{`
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
        outline: 2px solid #ffce6b !important;
        outline-offset: 1px !important;
        box-shadow: 0 0 0 3px rgba(255, 206, 107, 0.35) !important;
        background: #275866 !important;
        color: #ffffff !important;
        border-color: #ffce6b !important;
        position: relative !important;
        z-index: 2 !important;
      }
    `}</style>
    <Focusable flow-children="column" style={{
      background:"#0c1720",
      color:"#edf5fa",
      padding:"8px 12px",
      borderRadius:8,
      borderLeft:"4px solid #64d5bd",
      width:"100%",
      minWidth:0,
      boxSizing:"border-box",
      display:"flex",
      flexDirection:"column",
      maxHeight:"calc(100vh - var(--basicui-header-height, 0px) - var(--gamepadui-current-footer-height, 40px) - 16px)",
    }}>
      {/* Compact Header */}
      <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",gap:8,marginBottom:4}}>
        <div style={{display:"flex",alignItems:"baseline",gap:8,minWidth:0,flexWrap:"wrap"}}>
          <span style={{fontSize:16,fontWeight:700,color:"#fff"}}>{pickedUnique || result.identified_as || item.name}</span>
          <span style={{fontSize:11,color:"#78decc",fontWeight:600}}>
            {item.rarity.toUpperCase()}
            {item.name!==item.base ? ` · ${item.base}` : ""}
            {item.ilvl ? ` · iLvl ${item.ilvl}` : ""}
            {item.corrupted ? " · CORRUPT" : ""}
          </span>
        </div>
        <div style={{fontSize:11,color:"#9bb4c4",flexShrink:0}}>{league}</div>
      </div>

      {/* Compact Action Bar */}
      <Focusable flow-children="row" style={{display:"flex",gap:5,marginBottom:4,flexWrap:"wrap",padding:"1px 0"}}>
        {isGear && <DialogButtonPrimary
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={runManualSearch}
          style={{
            padding:"3px 10px",fontSize:11.5,lineHeight:"15px",fontWeight:700,
            background:dirty?"#2a7a69":undefined,
          }}
        >
          {busy ? "Searching…" : `Search (${activeIds.length})`}
        </DialogButtonPrimary>}
        <DialogButton className="exiledeck-btn exiledeck-chip" disabled={busy} onClick={runAutoSearch} style={chipStyle(false)}>Auto</DialogButton>
        {!!item.mods.length && <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>selectAll(!allModsOn)}
          style={chipStyle(false)}
        >
          {allModsOn?"None":"All"}
        </DialogButton>}
        <DialogButton className="exiledeck-btn exiledeck-chip" onClick={closeModal} style={chipStyle(false)}>✕ B</DialogButton>
        <TradeLinkButton search={result.search} onOpenBrowser={closePriceOverlay} disabled={busy} className="exiledeck-btn exiledeck-chip" style={{...chipStyle(false),marginLeft:"auto"}}/>
      </Focusable>

      {/* Compact Filter Chips */}
      {isGear && <Focusable flow-children="row" style={{display:"flex",gap:5,marginBottom:6,flexWrap:"wrap",padding:"1px 0"}}>
        {!!item.mods.length && <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>{
            const steps:Percent[]=hasTierMin(item)?["tier",...PERCENT_STEPS]:PERCENT_STEPS;
            applyPercent(steps[(steps.indexOf(percent)+1)%steps.length]);
          }}
          style={chipStyle(percent!==0)}
        >
          Roll {percentLabel(percent,"Any")}
        </DialogButton>}
        {item.category && item.rarity!=="Unique" && <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>{setMatchBase(!matchBase);setDirty(true)}}
          style={chipStyle(matchBase)}
        >
          {scopePreview}
        </DialogButton>}
        {item.ilvl && <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>{setUseIlvl(!useIlvl);setDirty(true)}}
          style={chipStyle(useIlvl)}
        >
          {useIlvl?`iLvl ${item.ilvl_min ?? item.ilvl}+`:"iLvl Any"}
        </DialogButton>}
        <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>{
            const idx=CORRUPTED_STEPS.indexOf(corrupted);
            setCorrupted(CORRUPTED_STEPS[(idx+1)%CORRUPTED_STEPS.length]);
            setDirty(true);
          }}
          style={chipStyle(corrupted!=="any")}
        >
          {corruptLabel}
        </DialogButton>
        <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>{setIncludeOffline(!includeOffline);setDirty(true)}}
          style={chipStyle(includeOffline)}
        >
          {includeOffline?"All Sellers":instantOnly()?"Instant":"Online"}
        </DialogButton>
        {hasPseudo(item) && <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>changeExtraOpts({pseudo:!extraOpts.pseudo})}
          style={chipStyle(extraOpts.pseudo)}
        >
          {extraOpts.pseudo?"Pseudo totals":"Individual mods"}
        </DialogButton>}
        {item.quality_potential && <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>changeExtraOpts({potential_quality:!extraOpts.potential_quality})}
          style={chipStyle(extraOpts.potential_quality)}
        >
          {extraOpts.potential_quality?"Quality: 20% potential":`Quality: ${item.quality??0}% current`}
        </DialogButton>}
        {canPotentialSockets(item) && <DialogButton
          className="exiledeck-btn exiledeck-chip"
          disabled={busy}
          onClick={()=>changeExtraOpts({potential_sockets:!extraOpts.potential_sockets})}
          style={chipStyle(extraOpts.potential_sockets)}
        >
          {extraOpts.potential_sockets?`Sockets: ${item.potential_sockets} potential`:`Sockets: ${item.sockets??0} current`}
        </DialogButton>}
      </Focusable>}

      {!!result.choose?.length && !pickedUnique && <Focusable flow-children="column" style={{background:"#122431",border:"1px solid #243b49",borderRadius:6,padding:"8px 10px",marginBottom:6}}>
        <div style={{fontSize:12,color:"#ffd487",fontWeight:600,marginBottom:5}}>
          Unidentified unique · {result.choose.length} uniques use {item.base}. Pick one to price it (A).
        </div>
        <Focusable flow-children="row" style={{display:"flex",flexWrap:"wrap",gap:5}}>
          {result.choose.map(name=><DialogButton key={name} className="exiledeck-btn exiledeck-chip" disabled={busy}
            onClick={()=>pickUnique(name)} style={chipStyle(false)}>{name}</DialogButton>)}
        </Focusable>
      </Focusable>}

      {/* Two-Column Content */}
      <Focusable flow-children="row" style={{display:"flex",gap:10,alignItems:"flex-start",flex:"0 1 auto",minHeight:0}}>
        {/* Left: Prices, Item Inspector (always visible) & Vertical Selectable Listings */}
        <Focusable flow-children="column" style={{
          flex:"0 0 42%",
          background:"#122431",
          borderRadius:6,
          padding:"5px 9px",
          border:"1px solid #243b49",
          boxSizing:"border-box",
          maxHeight:"100%",
          overflowY:"auto",
        }}>
          {dirty && <div style={{background:"#3b2f12",color:"#ffd487",padding:"3px 7px",borderRadius:4,fontSize:11,fontWeight:600,marginBottom:5}}>
            Filters changed — press Search
          </div>}
          {result.sample!==undefined && <div style={{background:"#1b3342",padding:"4px 7px",borderRadius:4,marginBottom:3,fontSize:11.5,display:"flex",alignItems:"baseline",gap:8}}>
            <div style={{flex:1,minWidth:0,overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"}}>
            <b>{result.total==null?"Matches unknown":result.total+(result.total==="1"?" match":" matches")}</b>
            {result.scope && <span style={{color:"#b0c7d5"}}> · {result.scope}</span>}
            </div>
            <div style={{flexShrink:0,color:result.sample<3?"#ffd487":"#78decc",fontSize:10.5}}>
              {result.sample} {result.sample===1?"price":"prices"} used
              {result.checkedAt ? " · "+result.checkedAt : ""}
            </div>
          </div>}
          {result.error && <div style={{color:"#ffd487",fontSize:12,marginBottom:5}}>{result.error}</div>}          {result.price_fixed && <div style={{background:"#3b1d1d",color:"#ff9b8f",padding:"4px 7px",borderRadius:4,fontSize:11,fontWeight:600,marginBottom:5}}>
            Likely price fixed · most listings use unusual currencies
          </div>}
          {result.quotes?.map(q=><div key={q.name} style={{display:"flex",flexWrap:"wrap",alignItems:"center",justifyContent:"space-between",columnGap:8,padding:"2px 0",borderBottom:"1px solid #294150",fontSize:16}}>
            <Amount coin={q} amount={q.amount} size={22}/>
            {q.count!==undefined && <div style={{fontSize:10.5,color:"#a8c0cf"}}>
              {q.low===q.high?"Ask "+q.low:"Range "+q.low+"–"+q.high} · {q.count} {q.count===1?"listing":"listings"}
            </div>}
          </div>)}
          {inspectIdx!==null && result.listings?.[inspectIdx] && (()=>{
            const l=result.listings[inspectIdx];
            const hasDetails=Boolean(l.item_name || l.base || l.props?.length || l.implicits?.length || l.runes?.length || l.fractured?.length || l.explicits?.length);
            return <div style={{
              marginTop:6,
              background:"#0a141c",
              border:"1px solid #ffce6b",
              borderRadius:5,
              padding:"6px 8px",
              fontSize:11,
              lineHeight:1.35,
            }}>
              <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",gap:6,marginBottom:2}}>
                <span style={{color:"#ffce6b",fontWeight:700,fontSize:12}}>{l.item_name || l.base || "Listed Item"}</span>
                <Amount coin={l} amount={l.amount} size={15} showName={false}/>
              </div>
              <div style={{fontSize:10,color:"#9bb4c4",marginBottom:3}}>
                {l.base && l.base!==l.item_name ? l.base : ""}
                {l.ilvl ? `${l.base && l.base!==l.item_name ? " · " : ""}iLvl ${l.ilvl}` : ""}
                {l.sockets ? ` · ${l.sockets} ${l.sockets===1?"socket":"sockets"}` : ""}
                {l.corrupted ? " · CORRUPTED" : ""}
                {l.age ? ` · ${l.age} ago` : ""}
              </div>
              {!!l.props?.length && <div style={{fontSize:10,color:"#cbdbe6",marginBottom:3,paddingBottom:3,borderBottom:"1px solid #1f3340"}}>
                {l.props.join(" · ")}
              </div>}
              {!hasDetails && <div style={{color:"#8fa9ba",fontSize:10.5}}>No item modifiers returned for this listing.</div>}
              {l.implicits?.map((m,idx)=><div key={"imp"+idx} style={{color:"#78decc"}}>[IMP] {m}</div>)}
              {l.runes?.map((m,idx)=><div key={"run"+idx} style={{color:"#ffd487"}}>[RUNE] {m}</div>)}
              {l.fractured?.map((m,idx)=><div key={"fra"+idx} style={{color:"#e8c57b"}}>[FRAC] {m}</div>)}
              {l.explicits?.map((m,idx)=><div key={"exp"+idx} style={{color:"#a8ccf0"}}>{m}</div>)}
            </div>;
          })()}
          {!!result.listings?.length && <div style={{marginTop:4}}>
            <div style={{fontSize:10,letterSpacing:.6,color:"#8fa9ba",marginBottom:2}}>
              LISTINGS <span style={{color:"#64d5bd"}}>(A: inspect · →: mods)</span>
            </div>
            <div style={{display:"flex",flexDirection:"column",gap:2,padding:"1px 0"}}>
              {result.listings.slice(0,10).map((l,i)=>{
                const selected=inspectIdx===i;
                const label=l.base || l.item_name || "";
                return <DialogButton
                  key={i}
                  className="exiledeck-btn"
                  onClick={()=>setInspectIdx(selected?null:i)}
                  style={{
                    display:"flex",alignItems:"center",justifyContent:"space-between",gap:6,
                    width:"100%",padding:"2px 7px",minWidth:0,borderRadius:4,fontSize:11.5,lineHeight:"15px",
                    background:selected?"#234d5b":"#1a303e",
                    color:"#edf5fa",
                    border:selected?"1px solid #ffce6b":"1px solid #2b4554",
                  }}
                >
                  <span style={{display:"inline-flex",alignItems:"center",gap:4,flexShrink:0}}>
                    <span style={{fontWeight:700}}>{l.amount}</span>
                    <CoinIcon coin={l} size={15}/>
                    {l.age && <span style={{color:"#9ab4c4",fontSize:10.5}}>{l.age}</span>}
                    {(l.count??1)>1 && <span style={{color:"#ffd487",fontSize:10.5,fontWeight:700}}>×{l.count}</span>}
                  </span>
                  <span style={{fontSize:10.5,color:selected?"#ffce6b":"#9ab4c4",overflow:"hidden",textOverflow:"ellipsis",whiteSpace:"nowrap"}}>
                    {selected ? "▼ Hide" : label}
                  </span>
                </DialogButton>;
              })}
            </div>
          </div>}
          {result.match && <div style={{marginTop:3,fontSize:11,fontWeight:600,color:/Base only|Offline/.test(result.match)?"#ffd487":"#78decc"}}>
            {result.automatic?"Auto":"Manual"} · {result.match}{(result.attempts||0)>1?" · Step "+result.attempts:""}
          </div>}
        </Focusable>

        {/* Right: Full Interactive Mod Checklist */}
        <Focusable flow-children="column" style={{flex:1,minWidth:0,maxHeight:"100%",overflowY:"auto",padding:"2px 4px"}}>
          {!!extras.length && <div style={{fontSize:11,color:"#78decc",fontWeight:600,marginBottom:4}}>
            PSEUDO &amp; ITEM PROPERTIES ({Object.keys(selectedExtras).length} / {extras.length} ON)
          </div>}
          {extras.map((e,i)=>{
            const isOn=Object.prototype.hasOwnProperty.call(selectedExtras,e.id);
            const curMin=selectedExtras[e.id];
            const roll=extraRoll(e,extraOpts);
            const muted=e.kind==="pseudo" && !extraOpts.pseudo;
            return <Focusable key={e.id || i} flow-children="row" style={{display:"flex",alignItems:"center",gap:4,marginBottom:3,opacity:muted?0.55:1}}>
              <DialogButton
                className="exiledeck-btn"
                disabled={busy||muted}
                onClick={()=>toggleExtra(e)}
                style={{
                  flex:1,minWidth:0,textAlign:"left",padding:"4px 8px",fontSize:11.5,lineHeight:"15px",borderRadius:4,
                  background:isOn?"#173945":"#111e27",
                  color:isOn?"#eef8fc":"#7d95a6",
                  border:isOn?"1px solid #59ccb4":"1px solid #223542",
                }}
              >
                <span style={{color:isOn?"#64d5bd":"#5a7282",fontWeight:700,marginRight:5}}>{isOn?"☑":"☐"}</span>
                <span style={{color:isOn?"#ffd487":"#6d8291",marginRight:4}}>{e.kind==="pseudo"?"[PSEUDO]":e.exceptional?"[EXCEPTIONAL]":"[PROP]"}</span>
                <span>{extraLabel(e,extraOpts)}</span>
              </DialogButton>
              {isOn && roll!==null && e.id!==SOCKET_ID && <>
                <DialogButton className="exiledeck-btn exiledeck-chip" disabled={busy} onClick={()=>nudgeExtra(e,-1)}
                  style={{width:24,padding:"4px 6px",fontSize:12,lineHeight:"15px",fontWeight:700,background:"#162a36",color:"#c7d9e3",border:"1px solid #2b4554"}}>−</DialogButton>
                <div style={{minWidth:38,textAlign:"center",fontSize:11,fontWeight:700,color:"#78decc"}}>
                  {curMin!==null && curMin!==undefined ? `min ${curMin}` : "Any"}
                </div>
                <DialogButton className="exiledeck-btn exiledeck-chip" disabled={busy} onClick={()=>nudgeExtra(e,1)}
                  style={{width:24,padding:"4px 6px",fontSize:12,lineHeight:"15px",fontWeight:700,background:"#162a36",color:"#c7d9e3",border:"1px solid #2b4554"}}>+</DialogButton>
              </>}
              {isOn && e.id===SOCKET_ID && <div style={{minWidth:38,textAlign:"center",fontSize:11,fontWeight:700,color:"#78decc"}}>min {curMin}</div>}
            </Focusable>;
          })}
          <div style={{display:"flex",justifyContent:"space-between",fontSize:11,color:"#78decc",fontWeight:600,marginBottom:4,marginTop:extras.length?6:0}}>
            <span>MODIFIERS ({activeMods.length} / {item.mods.length} ON)</span>
            <span style={{color:"#8fa9ba",fontWeight:400}}>← listings · A toggle</span>
          </div>
          {!item.mods.length && <div style={{fontSize:12,color:"#9bb4c4",padding:"6px 0"}}>
            {item.rarity==="Gem" ? (result.details?.join(" · ") || "Exact gem search") : "No filterable modifiers parsed on this item."}
          </div>}
          {item.mods.map((m,i)=>{
            const covered=coveredSources.has(m.id);
            const isOn=!covered && Object.prototype.hasOwnProperty.call(selectedMods,m.id);
            const curMin=selectedMods[m.id];
            return <Focusable key={m.id || i} flow-children="row" style={{display:"flex",alignItems:"center",gap:4,marginBottom:3}}>
              <DialogButton
                className="exiledeck-btn"
                disabled={busy||covered}
                onClick={()=>toggleMod(m)}
                style={{
                  flex:1,
                  minWidth:0,
                  textAlign:"left",
                  padding:"4px 8px",
                  fontSize:11.5,
                  lineHeight:"15px",
                  borderRadius:4,
                  background:isOn?"#173945":"#111e27",
                  color:isOn?"#eef8fc":"#7d95a6",
                  border:isOn?"1px solid #59ccb4":"1px solid #223542",
                }}
              >
                <span style={{color:isOn?"#64d5bd":"#5a7282",fontWeight:700,marginRight:5}}>{isOn?"☑":"☐"}</span>
                {covered && <span style={{color:"#6d8291",marginRight:4}}>[in pseudo]</span>}
                {modPrefix(m) && <span style={{color:isOn?"#ffd487":"#6d8291",marginRight:4}}>{modPrefix(m)}</span>}
                <span>{modLabel(m)}</span>{m.range_text && <span style={{color:isOn?"#9fd8ff":"#5f7a8c",marginLeft:5}}>({m.range_text.slice(m.range_text.indexOf(" (")+2)}</span>}
              </DialogButton>
              {isOn && m.fractured_id && <FracturedToggle only={fracturedOnly.includes(m.id)} disabled={busy} onToggle={()=>toggleFractured(m)}/>}
              {isOn && m.roll!==null && <>
                <DialogButton
                  className="exiledeck-btn exiledeck-chip"
                  disabled={busy}
                  onClick={()=>nudgeMod(m,-1)}
                  style={{width:24,padding:"4px 6px",fontSize:12,lineHeight:"15px",fontWeight:700,background:"#162a36",color:"#c7d9e3",border:"1px solid #2b4554"}}
                >−</DialogButton>
                <div style={{minWidth:isRangeMod(m)?76:44,textAlign:"center",fontSize:11,fontWeight:700,color:"#78decc",whiteSpace:"nowrap"}}>
                  {isRangeMod(m)
                    ? m.tier_range && curMin===m.tier_min ? `≥ ${m.tier_range[0]} to ${m.tier_range[1]}` : rangeText(m.lo!,m.hi!,Object.prototype.hasOwnProperty.call(rangeScales,m.id)?rangeScales[m.id]:rangeScaleForMin(m.lo!,m.hi!,curMin,plainPercent(percent)))
                    : (curMin!==null && curMin!==undefined ? `min ${m.fractured_share && fracturedOnly.includes(m.id)?Math.max(1,Math.floor(curMin*m.fractured_share)):curMin}` : "Any")}
                </div>
                <DialogButton
                  className="exiledeck-btn exiledeck-chip"
                  disabled={busy}
                  onClick={()=>nudgeMod(m,1)}
                  style={{width:24,padding:"4px 6px",fontSize:12,lineHeight:"15px",fontWeight:700,background:"#162a36",color:"#c7d9e3",border:"1px solid #2b4554"}}
                >+</DialogButton>
              </>}
            </Focusable>;
          })}
          {!!item.unmatched?.length && <div style={{marginTop:6,fontSize:10.5,color:"#8aa3b4",lineHeight:1.35}}>
            <div style={{color:"#ffd487"}}>Unmatched lines:</div>
            {item.unmatched.map((u,i)=><div key={i}>· {u}</div>)}
          </div>}
        </Focusable>
      </Focusable>
    </Focusable>
  </ModalRoot>;
}

function reportOverlayOpen(open:boolean){
  void setOverlayOpen(open).catch(()=>{});
}

function closePriceOverlay(){
  closeTradeLink();
  const modal=activeModal;
  activeModal=null;
  reportOverlayOpen(false);
  if(modal){
    try{modal.Close()}catch{}
  }
}

function openPriceOverlay(item:Gear,raw:string,league:string,res:Reply){
  void hideOverlay();
  closeTradeLink();
  if(activeModal){
    try{activeModal.Close()}catch{}
    activeModal=null;
  }
  reportOverlayOpen(true);
  activeModal=showModal(
    <PriceOverlayModal item={item} raw={raw} league={league} initialResult={res}/>,
    window,
    {fnOnClose:()=>{activeModal=null;reportOverlayOpen(false)}}
  );
}

async function triggered(raw:string,message:string,generation?:number){
  // A repeat of the same check is ignored, but a newer check (after a dismissal) still runs.
  if(running && generation===activeGeneration)return;
  if(raw){latest=raw;lastQuote=undefined}
  running=true;
  activeGeneration=generation;
  reportBusy(true,generation);
  try{
    if(!raw)throw Error(message || "No new item detected.");
    const info=await query("leagues","","",[]);
    const list=info.leagues||[];
    const saved=getStored(key,"DeckQuote.league");
    const league=list.includes(saved)?saved:list[0];
    if(!league)throw Error(info.error||"League lookup failed. Run Test connection.");
    const data=await query("read",raw,league,[]);
    if(!data.item)throw Error(data.error||"Unsupported item.");
    const res=await autoPrice(raw,league);
    // The hotkey dismissed this check while it was loading: show nothing.
    if(!await stillCurrent(generation))return;
    if(res.quotes?.length || res.sample!==undefined){
      lastQuote={raw,league,result:res};
      if(data.item.rarity!=="Currency"){
        openPriceOverlay(data.item,raw,league,res);
        if(!await stillCurrent(generation))closePriceOverlay();
      }else{
        await showQuote(data.item,res,league,generation);
      }
    }else await show(data.item.name,res.error||"No price available.",generation);
  }catch(e){
    if(await stillCurrent(generation))await show("ExileDeck",e instanceof Error?e.message:"Check Decky connection.",generation);
  }finally{if(activeGeneration===generation)running=false;reportBusy(false,generation)}
}

function QuoteView({result,item,dirty}:{result:Reply,item?:Gear,dirty?:boolean}){
  const {quotes,listings,total,sample,match,scope,bounds}=result;
  const activeCount=item?.mods.length?item.mods.filter(m=>bounds && Object.prototype.hasOwnProperty.call(bounds,m.id)).length:0;
  return <>
    {dirty && <div style={{background:"#3b2f12",color:"#ffd487",margin:"8px -12px 0",padding:"6px 12px",fontSize:12,fontWeight:600}}>
      Filters changed — tap Search below to update
    </div>}
    {sample!==undefined && <div style={{background:"#1e3847",margin:"8px -12px",padding:"7px 12px",fontSize:13}}>
      <b>{total==null?"Matches unknown":total+(total==="1"?" match":" matches")}</b>
      {scope && <span style={{color:"#b0c7d5"}}> · {scope}</span>}
      <div style={{color:sample<3?"#ffd487":"#78decc",fontSize:12}}>
        {sample} {sample===1?"price":"prices"} used
        {result.checkedAt ? " · "+result.checkedAt : ""}
      </div>
    </div>}
    {sample===undefined && result.checkedAt && <div style={{fontSize:12,color:"#b0c7d5"}}>Checked at {result.checkedAt}</div>}
    {result.error && <div style={{color:"#ffd487",marginTop:4}}>{result.error}</div>}
    {result.price_fixed && <div style={{color:"#ff9b8f",marginTop:4,fontWeight:600}}>Likely price fixed · most listings use unusual currencies</div>}
    {!!result.choose?.length && <div style={{color:"#ffd487",marginTop:4}}>Unidentified unique · open the overlay to pick which unique this is: {result.choose.join(", ")}</div>}
    {result.stack && !!result.stack.rows.length && <div style={{marginTop:6,fontSize:12,color:"#c7d9e3"}}>
      <div style={{fontSize:11,letterSpacing:.5,color:"#8fa9ba"}}>STACK VALUE · you have {result.stack.have}{result.stack.full?` · full stack ${result.stack.full}`:""}</div>
      {result.stack.rows.map(r=><div key={r.name} style={{display:"flex",alignItems:"center",gap:6,marginTop:2}}>
        <span>{result.stack!.have} × → {r.have}</span><CoinIcon coin={r} size={16}/>
        {r.full && <span style={{color:"#9bb4c4"}}>· full {result.stack!.full} × → {r.full}</span>}
      </div>)}
    </div>}
    {!!quotes?.length && <div style={{fontSize:12,color:"#b0c7d5"}}>{result.source}</div>}
    {quotes?.map(q=><div key={q.name} style={{padding:"7px 0",borderBottom:"1px solid #34505f",fontSize:19}}>
      <Amount coin={q} amount={q.amount} size={26}/>
      {q.count!==undefined && <div style={{fontSize:13,color:"#b0c7d5"}}>
        {q.low===q.high?"Ask "+q.low:"Range "+q.low+"–"+q.high} · {q.count} {q.count===1?"listing":"listings"}
      </div>}
    </div>)}
    {!!listings?.length && <div style={{marginTop:7,fontSize:12,color:"#b0c7d5"}}>
      <div style={{fontSize:11,letterSpacing:.5,marginBottom:3,opacity:.85}}>LOWEST LISTINGS</div>
      <div style={{display:"flex",flexWrap:"wrap",gap:"4px 6px"}}>
        {listings.slice(0,6).map((l,i)=><span key={i} style={{
          display:"inline-flex",alignItems:"center",gap:4,
          background:"#1b3240",padding:"2px 6px",borderRadius:3,color:"#e5f1f7"
        }}>
          <span>{l.amount}</span>
          <CoinIcon coin={l} size={16}/>
          {l.age?<span style={{color:"#92aebf"}}>· {l.age}</span>:null}
        </span>)}
      </div>
    </div>}
    {match && <div style={{marginTop:8,fontSize:13,color:/Base only|Offline/.test(match)?"#ffd487":"#78decc",fontWeight:600}}>
      {result.automatic?"Auto":"Manual"} · {match}{(result.attempts||0)>1?" · Step "+result.attempts:""}
      {item?.mods.length?` · ${activeCount}/${item.mods.length} mods`:""}
    </div>}
    {result.details?.map((line,i)=><div key={i} style={{fontSize:12,color:"#c7d9e3"}}>✓ {line}</div>)}
  </>
}

function GemLookup({league}:{league:string}){
  const [catalog,setCatalog]=useState<string[]>([]);
  const [search,setSearch]=useState("");
  const [name,setName]=useState("");
  const [level,setLevel]=useState("Any");
  const [quality,setQuality]=useState("Any");
  const [sockets,setSockets]=useState("Any");
  const [corrupted,setCorrupted]=useState(false);
  const [busy,setBusy]=useState(true);
  const [result,setResult]=useState<Reply>({});
  useEffect(()=>{
    query("gems","","",[]).then(r=>{
      setCatalog(r.gems||[]);
      if(r.error)setResult(r);
    }).catch(()=>setResult({error:`Gem list unavailable. Try ${getHotkey()} on a gem.`})).finally(()=>setBusy(false));
  },[]);
  const canType=Boolean(TextField);
  const term=search.trim().toLowerCase();
  const matches=catalog.filter(n=>n.toLowerCase().includes(term))
    .sort((a,b)=>Number(b.toLowerCase().startsWith(term))-Number(a.toLowerCase().startsWith(term)));
  const selected=matches.includes(name)?name:matches[0];
  const uncut=selected?.startsWith("Uncut ");
  function field(label:string,values:string[],value:string,set:(s:string)=>void){
    return <Row><DropdownItem label={label} layout="below" disabled={busy}
      selectedOption={value} rgOptions={values.map(data=>({label:data,data}))}
      onChange={({data})=>{set(data);setResult({})}}/></Row>
  }
  async function lookup(){
    if(!selected||busy)return;
    setBusy(true);setResult({});
    try{
      const lines=["Rarity: Gem",selected,"--------"];
      if(!uncut){
        if(level!=="Any")lines.push("Level: "+level);
        if(quality!=="Any")lines.push("Quality: "+quality);
        if(sockets!=="Any")lines.push("Sockets: "+sockets);
        if(corrupted)lines.push("Corrupted");
      }
      setResult(await autoPrice(lines.join("\n"),league));
    }catch{setResult({error:"Gem lookup failed. Reopen ExileDeck."})}
    finally{setBusy(false)}
  }
  const options=(max:number,min=1)=>["Any",...Array.from({length:max-min+1},(_,i)=>String(max-i))];
  return <>
    {!!catalog.length && canType && <Row><TextField label="Gem name" placeholder="Type part of a name" value={search} disabled={busy}
      onChange={e=>{setSearch(e.target.value);setName("");setResult({})}}/></Row>}
    {selected && <>
      {canType && matches.length>40 && <Row><div style={{fontSize:12}}>Showing 40 of {matches.length} gems. Type to narrow the list.</div></Row>}
      {field("Gem",canType?matches.slice(0,40):matches,selected,setName)}
      {!uncut && <>
        {field("Level",options(21),level,setLevel)}
        {field("Quality (%)",options(23,0),quality,setQuality)}
        {field("Support sockets",options(5),sockets,setSockets)}
        <Row><ToggleField label="Corrupted" disabled={busy} checked={corrupted} onChange={v=>{setCorrupted(v);setResult({})}}/></Row>
      </>}
      <Row><ButtonItem layout="below" disabled={busy} onClick={lookup}>Find gem prices</ButtonItem></Row>
    </>}
    <Row><div style={cardStyle}>
      {busy?"Loading…":selected?<b>{selected}</b>:catalog.length?"No matching name.":null}
      <QuoteView result={result}/>
    </div></Row>
  </>
}

function WaystoneDangerSettings({hotkey}:{hotkey:string}){
  const [off,setOff]=useState<string[]>(dangerOff);
  const [open,setOpen]=useState(false);
  return <>
    <Row><ButtonItem layout="below" onClick={()=>setOpen(!open)}>
      {open?"Hide":"Edit"} Waystone danger mods ({WAYSTONE_DANGERS.length-off.filter(id=>WAYSTONE_DANGERS.some(d=>d[0]===id)).length}/{WAYSTONE_DANGERS.length} on)
    </ButtonItem></Row>
    {open && <Row><div style={{fontSize:12,color:"#b0c7d5"}}>Used by {hotkey} on a hovered Waystone. Red = deadly, orange = warning.</div></Row>}
    {open && WAYSTONE_DANGERS.map(([id,text,level])=><Row key={id}><ToggleField
      label={text}
      description={level==="deadly"?"Deadly · red":"Warning · orange"}
      checked={!off.includes(id)}
      onChange={v=>{
        const next=v?off.filter(x=>x!==id):[...off.filter(x=>x!==id),id];
        setOff(next);
        localStorage.setItem(dangerKey,JSON.stringify(next));void setWaystoneOff(next);
      }}/></Row>)}
  </>;
}

function ChatCommandSettings({keys,onPick}:{keys:Record<string,string>,onPick:(command:string,key:string)=>void}){
  const [open,setOpen]=useState(false);
  return <>
    <Row><ButtonItem layout="below" onClick={()=>setOpen(!open)}>
      {open?"Hide":"Edit"} chat command hotkeys ({Object.keys(keys).length}/{CHAT_COMMANDS.length} on)
    </ButtonItem></Row>
    {open && <Row><div style={{fontSize:12,color:"#b0c7d5"}}>One press sends one command while Path of Exile 2 is focused.</div></Row>}
    {open && CHAT_COMMANDS.map(([command,text])=><Row key={command}><DropdownItem
      label={command}
      description={text}
      layout="below"
      selectedOption={keys[command]||""}
      rgOptions={CHAT_HOTKEY_OPTIONS}
      onChange={({data})=>onPick(command,data)}
    /></Row>)}
  </>;
}

function PriceCheckSettings(){
  const [tier,setTier]=useState(tierDefault);
  const [instant,setInstant]=useState(instantOnly);
  const [retry,setRetry]=useState(autoRetry);
  const [open,setOpen]=useState(false);
  return <>
    <Row><ButtonItem layout="below" onClick={()=>setOpen(!open)}>{open?"Hide":"Edit"} price check settings</ButtonItem></Row>
    {open && <Row><ToggleField
      label="Start at tier minimum"
      description={tier?"Rare and magic items: search from the lower end of each mod's tier, but never below 80% of the roll":"Rare and magic items: search from 80% of each roll"}
      checked={tier}
      onChange={v=>{setTier(v);localStorage.setItem(tierDefaultKey,String(v))}}/></Row>}
    {open && <Row><ToggleField
      label="Instant buyout only"
      description={instant?"In-person listings are ignored; they are often price fixers":"In-person listings are included"}
      checked={instant}
      onChange={v=>{setInstant(v);localStorage.setItem(instantOnlyKey,String(v))}}/></Row>}
    {open && <Row><ToggleField
      label="Retry with fewer filters"
      description={retry?"If nothing is found, Auto searches again with fewer filters":"One search per price check; loosen the filters yourself if nothing is found"}
      checked={retry}
      onChange={v=>{setRetry(v);localStorage.setItem(autoRetryKey,String(v))}}/></Row>}
  </>;
}

const cardStyle={background:"#122431",borderLeft:"3px solid #64d5bd",padding:"12px",borderRadius:5,fontSize:14,lineHeight:1.5,overflowWrap:"anywhere" as const};

const percentOptions=(tier:boolean):{label:string,data:Percent}[]=>[
  ...(tier?[{label:tierDefault()?"Tier minimum (Default)":"Tier minimum",data:"tier" as const}]:[]),
  {label:"100% (Exact roll)",data:100},
  {label:"90%",data:90},
  {label:tier && tierDefault()?"80%":"80% (Default)",data:80},
  {label:"70%",data:70},
  {label:"60%",data:60},
  {label:"Any roll (0%)",data:0},
];

const CORRUPTED_OPTIONS:[string,"any"|"true"|"false"][]=[
  ["Any","any"],
  ["Uncorrupted only","false"],
  ["Corrupted only","true"],
];

function Panel(){
  const [lookup,setLookup]=useState(false);
  const [hotkey,setHotkey]=useState<string>(getHotkey);
  const [runeHotkey,setRuneHotkey]=useState<string>(getRuneHotkey);
  const [chatHotkeys,setChatHotkeys]=useState<Record<string,string>>(getChatHotkeys);
  const [hotkeyNote,setHotkeyNote]=useState("");
  const chatCommandOn=(k:string)=>Object.keys(chatHotkeys).find(command=>chatHotkeys[command]===k);
  function pickChatHotkey(command:string,k:string){
    const other=k?chatCommandOn(k):undefined;
    const owner=k===hotkey?"price-check":k===runeHotkey?"Waystone / rune check":other!==command?other:undefined;
    if(k&&owner){
      setHotkeyNote(`${k} is already the ${owner} hotkey. Pick another key.`);
      return;
    }
    const next={...chatHotkeys};
    if(k)next[command]=k;else delete next[command];
    setHotkeyNote("");
    setChatHotkeys(next);
    localStorage.setItem(chatHotkeysKey,JSON.stringify(next));
    void setChatHotkeysBackend(next);
  }
  const visible=useQuickAccessVisible();
  const [status,setStatus]=useState<History>();
  async function refresh(enabled:boolean|null){
    const r=await settings(enabled);
    if(enabled!==null)localStorage.setItem(modeKey,String(enabled));
    setStatus(r);
  }
  const [leagues,setLeagues]=useState<string[]>([]);
  const [league,setLeague]=useState("");
  const [data,setData]=useState<Reply>({});
  const [result,setResult]=useState<Reply>({});
  const [filters,setFilters]=useState<string[]>([]);
  const [percent,setPercent]=useState<Percent>(80);
  const [matchBase,setMatchBase]=useState<boolean>(false);
  const [useIlvl,setUseIlvl]=useState<boolean>(false);
  const [corrupted,setCorrupted]=useState<"any"|"true"|"false">("any");
  const [includeOffline,setIncludeOffline]=useState<boolean>(false);
  const [dirty,setDirty]=useState<boolean>(false);
  const [busy,setBusy]=useState("");
  const [warning,setWarning]=useState("");
  const [report,setReport]=useState<Reply>();
  const [lastErr,setLastErr]=useState<ErrorReport|null>(null);
  const [errOpen,setErrOpen]=useState(false);
  const [errCopied,setErrCopied]=useState("");
  async function refreshLastErr(){
    try{
      const r=await getLastError();
      setLastErr(r && r.error ? r : null);
    }catch{}
  }
  useEffect(()=>{if(visible)void refreshLastErr();},[visible,result.error,data.error]);
  const item=data.item;
  const isGear=!!item && item.rarity!=="Currency" && item.rarity!=="Gem";

  function syncFromQuote(quote:Reply,gear?:Gear){
    setFilters(Object.keys(quote.bounds||{}));
    const f=quote.filters;
    setPercent(searchedPercent(f,gear));
    setMatchBase(f ? f.match_base : !gear?.category);
    setUseIlvl(Boolean(f?.use_ilvl));
    setCorrupted(f?.corrupted || "any");
    setIncludeOffline(f?.status==="any");
    setDirty(false);
  }

  async function diagnose(){
    if(busy)return;
    setBusy("Testing market services…");setReport(undefined);
    try{
      const r=await query("diagnostics","",league,[]);
      setReport(r);
      if(r.leagues?.length){
        setLeagues(r.leagues);
        setWarning(r.warning||"");
        if(!r.leagues.includes(league)){setLeague(r.leagues[0]);setResult({})}
      }
    }catch{setReport({error:"Decky backend unreachable."})}
    finally{setBusy("")}
  }
  async function check(raw:string,l:string){
    setBusy("Checking market…");
    const payload:SearchPayload={
      mods:filters,
      percent,
      match_base:matchBase,
      use_ilvl:useIlvl,
      corrupted,
      status:sellerStatus(includeOffline),
    };
    const quote=await query("price",raw,l,payload);
    quote.checkedAt=new Date().toLocaleTimeString("en-GB",{hour:"2-digit",minute:"2-digit"});
    if(raw===latest && (quote.quotes?.length || quote.sample!==undefined)){
      lastQuote={raw,league:l,result:quote};
    }
    setResult(quote);
    setDirty(false);
  }
  async function run(read:boolean,reuse=false){
    if(busy)return;
    setBusy("Loading…"); setReport(undefined);
    if(read)setResult({});
    try{
      let l=league;
      if(!l||read){
        const res=await query("leagues","","",[]);
        const list=res.leagues || [];
        if(!list.length){setResult({error:res.error||"No leagues found."});return}
        const saved=getStored(key,"DeckQuote.league");
        l=list.includes(saved)?saved:list[0];
        setLeague(l);setLeagues(list);setWarning(res.warning||"");
      }
      if(!read){await check(data.raw!,l);return}
      setData({});setFilters([]);setDirty(false);
      const raw=latest;
      if(!raw)return;
      const res=await query("read",raw,l,[]);
      if(!res.item){setResult(res);return}
      setData(res);
      setBusy("Finding comparable listings…");
      const quote=reuse && lastQuote?.raw===raw && lastQuote.league===l
        ?lastQuote.result:await autoPrice(raw,l);
      if(raw===latest)lastQuote=quote.quotes?.length || quote.sample!==undefined?{raw,league:l,result:quote}:undefined;
      syncFromQuote(quote,res.item);
      setResult(quote);
    }catch{setResult({error:"Decky connection failed. Reopen the panel."})}
    finally{setBusy("")}
  }
  useEffect(()=>{
    if(!visible)return;
    void refresh(null);void run(true,true);
    const tick=setInterval(()=>void refresh(null),2000);
    return ()=>clearInterval(tick);
  },[visible]);

  const searchLabel=isGear
    ? (filters.length
        ? `Search · ${filters.length} mod${filters.length===1?"":"s"} (${percentLabel(percent,"any")})`
        : `Search · ${matchBase||!item?.category?item?.base:"Any "+item?.category_label}`)
    : "Search";

  return <PanelSection>
    <Row><DropdownItem
      label="Price-check hotkey"
      layout="below"
      disabled={!!busy}
      selectedOption={hotkey}
      rgOptions={HOTKEY_OPTIONS}
      onChange={({data:hk})=>{
        if(hk===runeHotkey){
          setHotkeyNote(`${hk} is already the Waystone / rune check hotkey. Pick another key.`);
          return;
        }
        if(chatCommandOn(hk)){
          setHotkeyNote(`${hk} is already the ${chatCommandOn(hk)} hotkey. Pick another key.`);
          return;
        }
        setHotkeyNote("");
        setHotkey(hk);
        localStorage.setItem(hotkeyKey,hk);
        void setHotkeyBackend(hk);
      }}
    /></Row>
    <Row><DropdownItem
      label="Waystone / rune check hotkey"
      layout="below"
      disabled={!!busy}
      selectedOption={runeHotkey}
      rgOptions={RUNE_HOTKEY_OPTIONS}
      onChange={({data:rk})=>{
        if(rk===hotkey){
          setHotkeyNote(`${rk} is already the price-check hotkey. Pick another key.`);
          return;
        }
        if(chatCommandOn(rk)){
          setHotkeyNote(`${rk} is already the ${chatCommandOn(rk)} hotkey. Pick another key.`);
          return;
        }
        setHotkeyNote("");
        setRuneHotkey(rk);
        localStorage.setItem(runeHotkeyKey,rk);
        void setRuneHotkeyBackend(rk);
      }}
    /></Row>
    <ChatCommandSettings keys={chatHotkeys} onPick={pickChatHotkey}/>
    {hotkeyNote && <Row><div style={{fontSize:12,color:"#ffd487"}}>{hotkeyNote}</div></Row>}
    <Row><div style={{fontSize:12,lineHeight:1.5,color:"#b0c7d5"}}>
      {hotkey}: price check. {runeHotkey}: Expedition Runeshape values, or the Waystone danger check when you hover a Waystone (dangerous mods are marked red/orange on the tooltip).
    </div></Row>
    <WaystoneDangerSettings hotkey={runeHotkey}/>
    {status?.last && <Row><div style={{fontSize:13,lineHeight:1.6}}>
      <div>{status.last}</div>
      {status.history.map((r,i)=><div key={i} style={{color:r.best?"#ffd487":"#78decc"}}>{r.stack}× {r.name} · {r.coin?<Amount coin={r.coin} amount={r.price.split(" ")[0]} size={18}/>:r.price}</div>)}
    </div></Row>}
    {!!leagues.length && <Row><DropdownItem label="League" layout="below" disabled={!!busy}
      selectedOption={league} rgOptions={leagues.map(label=>({label,data:label}))}
      onChange={({data:l})=>{localStorage.setItem(key,l);setLeague(l);setResult({});setDirty(false)}}/></Row>}
    <PriceCheckSettings/>
    {!!league && <Row><ToggleField label="Gem lookup" description="Search by name without scanning an item." checked={lookup} onChange={setLookup}/></Row>}
    {lookup && league?<GemLookup key={league} league={league}/>:<>
    <Row><div style={cardStyle}>
      {warning && <div style={{color:"#ffd487",fontSize:12}}>{warning}</div>}
      <div style={{color:"#78decc",letterSpacing:1,fontSize:11}}>
        POE 2 · {item?.rarity.toUpperCase()||"PRICE CHECK"}
        {item?.ilvl?` · ILVL ${item.ilvl}`:""}
        {item?.corrupted?" · CORRUPTED":""}
      </div>
      {item && <div style={{fontSize:18,fontWeight:600}}>{item.name}</div>}
      {item && item.name!==item.base && <div style={{fontSize:13,color:"#b0c7d5"}}>{item.base}</div>}
      {busy?<div style={{color:"#ffd487",marginTop:6}}>{busy}</div>:<QuoteView result={result} item={item} dirty={dirty}/>}
      {!item && !busy && <div>Select gear, a gem or currency and press {hotkey}.</div>}
    </div></Row>
    {item && data.raw && league && item.rarity!=="Currency" && <Row><ButtonItem layout="below" disabled={!!busy} onClick={()=>openPriceOverlay(item,data.raw!,league,result)}>
      Open full PoE Overlay
    </ButtonItem></Row>}
    {isGear && <Row><ButtonItem layout="below" disabled={!!busy} onClick={()=>run(false)}>{searchLabel}</ButtonItem></Row>}
    <Row><ButtonItem layout="below" disabled={!!busy} onClick={()=>run(true)}>Auto price last scan</ButtonItem></Row>
    {!!item?.mods.length && <>
      <Row><div style={{display:"flex",justifyContent:"space-between",alignItems:"center",width:"100%",fontSize:13,color:"#78decc",fontWeight:600}}>
        <span>Modifiers ({filters.length} / {item.mods.length} ON)</span>
        <span style={{fontSize:11,color:"#b0c7d5",fontWeight:400}}>Toggle to filter</span>
      </div></Row>
      <Row><ButtonItem layout="below" disabled={!!busy} onClick={()=>{
        const allOn=filters.length===item.mods.length;
        setFilters(allOn?[]:item.mods.map(m=>m.id));
        setDirty(true);
      }}>{filters.length===item.mods.length?"Clear all mods":"Select all mods"}</ButtonItem></Row>
      {item.mods.map((m,i)=>{
        const checked=filters.includes(m.id);
        const searched=result.bounds && Object.prototype.hasOwnProperty.call(result.bounds,m.id);
        const searchedVal=searched ? result.bounds![m.id] : undefined;
        const previewMin=defaultModMin(m,percent);
        const rangeDesc=(scale:number|null,min:number|null|undefined)=>{
          if(scale===null)return "any";
          const [a,b]=shownRange(m,scale,min);
          return `≥ ${a} to ${b}` + (min!==null && min!==undefined ? ` (avg ≥ ${min})` : "");
        };
        const desc=checked
          ? (m.roll!==null
              ? (isRangeMod(m)
                  ? `ON · Roll ${m.lo} to ${m.hi} → Search ${rangeDesc(defaultRangeScale(m,percent),previewMin)}` + (searched && !dirty ? ` (used ${rangeDesc(rangeScaleForMin(m.lo!,m.hi!,searchedVal,plainPercent(percent)),searchedVal)})` : "")
                  : `ON · Roll ${m.roll} → Search min ${previewMin ?? "any"}` + (searched && !dirty ? ` (used min ${searchedVal ?? "any"})` : ""))
              : "ON · Mod present")
          : (m.roll!==null ? (isRangeMod(m) ? `OFF · Roll ${m.lo} to ${m.hi} (ignored)` : `OFF · Roll ${m.roll} (ignored)`) : "OFF · Ignored");
        return <Row key={m.id || i}><ToggleField
          label={modPrefix(m)+modLabel(m)}
          description={desc}
          checked={checked}
          disabled={!!busy}
          onChange={v=>{
            setFilters(v?[...filters,m.id]:filters.filter(id=>id!==m.id));
            setDirty(true);
          }}/></Row>
      })}
    </>}
    {isGear && <>
      <Row><div style={{fontSize:13,color:"#78decc",fontWeight:600}}>Search options</div></Row>
      {!!item?.mods.length && <Row><DropdownItem label="Minimum roll %" layout="below" disabled={!!busy}
        selectedOption={percent} rgOptions={percentOptions(hasTierMin(item))}
        onChange={({data:p})=>{setPercent(p);setDirty(true)}}/></Row>}
      {item?.category && item.rarity!=="Unique" && <Row><ToggleField
        label={`Exact base (${item.base})`}
        description={matchBase?`Searching ${item.base} only`:`Searching any ${item.category_label||"item in class"}`}
        checked={matchBase}
        disabled={!!busy}
        onChange={v=>{setMatchBase(v);setDirty(true)}}/></Row>}
      {item?.ilvl && <Row><ToggleField
        label={`Min Item Level (${item.ilvl_min ?? item.ilvl}+)`}
        description={useIlvl?`Only items with iLvl ≥ ${item.ilvl_min ?? item.ilvl}`:"Any item level"}
        checked={useIlvl}
        disabled={!!busy}
        onChange={v=>{setUseIlvl(v);setDirty(true)}}/></Row>}
      <Row><DropdownItem label="Corrupted" layout="below" disabled={!!busy}
        selectedOption={corrupted} rgOptions={CORRUPTED_OPTIONS.map(([label,data])=>({label,data}))}
        onChange={({data:c})=>{setCorrupted(c);setDirty(true)}}/></Row>
      <Row><ToggleField
        label="Include offline sellers"
        description={includeOffline?"Showing online & offline listings":instantOnly()?"Instant buyout only":"Instant buyout and online in-person sellers"}
        checked={includeOffline}
        disabled={!!busy}
        onChange={v=>{setIncludeOffline(v);setDirty(true)}}/></Row>
    </>}
    {!!item?.unmatched?.length && <Row><div style={{fontSize:12,color:"#92aebf",lineHeight:1.4,overflowWrap:"anywhere"}}>
      <div style={{color:"#ffd487",marginBottom:2}}>Unmatched lines (not in Trade filter):</div>
      {item.unmatched.map((u,i)=><div key={i}>· {u}</div>)}
    </div></Row>}
    </>}
    <Row><ButtonItem layout="below" disabled={!!busy} onClick={diagnose}>Test connection</ButtonItem></Row>
    {report && <Row><div style={{fontSize:14,lineHeight:1.6,overflowWrap:"anywhere"}}>
      {report.error||report.source}
      {report.rows?.map((line,i)=><div key={i} style={{color:line.endsWith("· OK")?"#78decc":"#ffd487"}}>{line}</div>)}
    </div></Row>}
    <Row><ButtonItem layout="below" onClick={()=>{const next=!errOpen;setErrOpen(next);if(next)void refreshLastErr();}}>
      {errOpen?"Hide last error details":(lastErr?.error?"Last error details (1)":"Last error details")}
    </ButtonItem></Row>
    {errOpen && (lastErr?.error ? <>
      <Row><ButtonItem layout="below" onClick={async()=>{
        try{
          const r=await copyLastError();
          if(r.text && navigator.clipboard?.writeText){
            try{await navigator.clipboard.writeText(r.text);}catch{}
          }
          setErrCopied(r.ok?"Copied report to clipboard":"No report to copy");
          setTimeout(()=>setErrCopied(""),2500);
        }catch{setErrCopied("Copy failed");}
      }}>{errCopied || "Copy report"}</ButtonItem></Row>
      <Row><div style={{fontSize:11,lineHeight:1.45,fontFamily:"monospace",background:"#131c24",border:"1px solid #2b4254",borderRadius:4,padding:"8px 10px",overflowWrap:"anywhere",whiteSpace:"pre-wrap",color:"#dce9f2"}}>
        <div style={{color:"#78decc",fontWeight:700}}>ExileDeck v{lastErr.version||APP_VERSION} · {lastErr.timestamp||""}</div>
        <div style={{color:"#ffd487",fontWeight:700,marginTop:3}}>Error: {lastErr.error}</div>
        <div style={{marginTop:3}}><b>HTTP:</b> {lastErr.http_status ?? "none"} · <b>League:</b> {lastErr.league||"-"}</div>
        {!!lastErr.api_body && <div style={{marginTop:4}}><b style={{color:"#ff9b8f"}}>API body:</b><br/>{lastErr.api_body}</div>}
        <div style={{marginTop:4}}><b style={{color:"#78decc"}}>Recovery:</b> {lastErr.recovery_steps?.length ? lastErr.recovery_steps.join(" ; ") : "none"}</div>
        {!!lastErr.query_json && <div style={{marginTop:4}}><b style={{color:"#78decc"}}>Query JSON:</b><br/>{lastErr.query_json}</div>}
        {!!lastErr.item_text && <div style={{marginTop:4}}><b style={{color:"#78decc"}}>Copied item (first 40 lines):</b><br/>{lastErr.item_text}</div>}
        {!!lastErr.log_path && <div style={{marginTop:4,opacity:.75}}>Saved: {lastErr.log_path}</div>}
      </div></Row>
    </> : <Row><div style={{fontSize:12,color:"#9bb4c4"}}>No failed price check recorded this session.</div></Row>)}
    <Row><div style={{fontSize:12,opacity:.8}}>ExileDeck v{APP_VERSION} · Asking prices only. Trade estimates use up to 10 low listings. Check the league and filters before selling.</div></Row>
  </PanelSection>
}

export default definePlugin(()=>{
  const handler=addEventListener("scan",triggered);
  const frame=addEventListener("screenshot",screenshot);
  const wsOcr=addEventListener("waystone_ocr",waystoneOcr);
  const poeFocus=addEventListener("poe2_focus",()=>{void warmOcr(loadBackendAsset).catch(()=>{})});
  const warmTimer=setTimeout(()=>{void warmOcr(loadBackendAsset).catch(()=>{})},3000);
  // Hotkey pressed while an overlay is open: the backend asks us to close the price-check modal.
  const closer=addEventListener("close_overlay",()=>{closePriceOverlay()});
  void settings(getStored(modeKey,"DeckQuote.runeshape")==="true");
  // Send the Waystone / rune key first so a price-check key saved as F10 is not refused as a conflict.
  void setRuneHotkeyBackend(getRuneHotkey()).then(()=>setHotkeyBackend(getHotkey())).then(()=>setChatHotkeysBackend(getChatHotkeys())).catch(()=>{});
  void setWaystoneOff(dangerOff());
  return {
    onDismount:()=>{
      removeEventListener("scan",handler);removeEventListener("screenshot",frame);removeEventListener("waystone_ocr",wsOcr);removeEventListener("poe2_focus",poeFocus);clearTimeout(warmTimer);removeEventListener("close_overlay",closer);
      reportOverlayOpen(false);
      activeFrame=-1;
      if(activeModal){
        try{activeModal.Close()}catch{}
        activeModal=null;
      }
    },
    name:"ExileDeck",titleView:<div className={staticClasses.Title}>ExileDeck</div>,
    content:<Panel/>,icon:<FaCoins/>
  }
});
