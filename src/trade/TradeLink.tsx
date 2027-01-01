import {DialogButton,DialogButtonPrimary,Focusable,ModalRoot,Navigation,showModal} from "@decky/ui";
import {QRCodeSVG} from "qrcode.react";
import {FaExternalLinkAlt} from "react-icons/fa";
import {TradeSearch,tradeSearchUrl} from "./link";

let activeModal:{Close:()=>void}|null=null;

export function closeTradeLink(){
  const modal=activeModal;
  activeModal=null;
  if(modal){
    try{modal.Close()}catch{}
  }
}

function TradeLinkModal({search,onOpenBrowser,closeModal}:{search:TradeSearch,onOpenBrowser:()=>void,closeModal?:()=>void}){
  const url=tradeSearchUrl(search);
  return <ModalRoot closeModal={closeModal} onCancel={closeModal}>
    <Focusable flow-children="column" style={{display:"flex",flexDirection:"column",alignItems:"center",gap:10}}>
      <div style={{fontSize:16,fontWeight:700}}>Official trade site · {search.league}</div>
      <DialogButtonPrimary onClick={()=>{
        onOpenBrowser();
        Navigation.CloseSideMenus();
        Navigation.NavigateToExternalWeb(url);
      }}>Open in Steam browser</DialogButtonPrimary>
      {/* The id contains the whole query, so the code gets dense with many filters: keep it large and at level L. */}
      <QRCodeSVG value={url} size={340} level="L" marginSize={4}/>
      <div style={{fontSize:12,opacity:.8}}>Or scan the code with your phone.</div>
    </Focusable>
  </ModalRoot>;
}

export function TradeLinkButton({search,onOpenBrowser,disabled,className,style}:{
  search?:TradeSearch|null,
  onOpenBrowser:()=>void,
  disabled?:boolean,
  className?:string,
  style?:object,
}){
  if(!search)return null;
  return <DialogButton className={className} style={style} disabled={disabled} onClick={()=>{
    closeTradeLink();
    activeModal=showModal(<TradeLinkModal search={search} onOpenBrowser={onOpenBrowser}/>,window);
  }}><span style={{display:"inline-flex",alignItems:"center",gap:5}}>Trade site<FaExternalLinkAlt size={9}/></span></DialogButton>;
}
