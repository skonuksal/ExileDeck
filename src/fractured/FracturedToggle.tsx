import {DialogButton} from "@decky/ui";

/** Search a fractured modifier by its value (Any) or only where it is fractured too. */
export function FracturedToggle({only,disabled,onToggle}:{only:boolean,disabled:boolean,onToggle:()=>void}){
  return <DialogButton
    className="exiledeck-btn exiledeck-chip"
    disabled={disabled}
    onClick={onToggle}
    style={{
      flex:"0 0 auto",padding:"4px 6px",fontSize:11,lineHeight:"15px",textAlign:"center",
      background:only?"#1f4b57":"#162a36",
      color:only?"#8ef0da":"#c7d9e3",
      border:only?"1px solid #64d5bd":"1px solid #2b4554",
    }}
  ><span style={{display:"inline-block",minWidth:52}}>{only?"Fractured":"Any"}</span></DialogButton>;
}
