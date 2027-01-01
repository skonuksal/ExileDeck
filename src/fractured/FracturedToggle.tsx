import {DialogButton} from "@decky/ui";
import {C} from "../theme/styles";

/** Search a fractured modifier by its value (Any) or only where it is fractured too. */
export function FracturedToggle({only,disabled,onToggle}:{only:boolean,disabled:boolean,onToggle:()=>void}){
  return <DialogButton
    className="exiledeck-btn exiledeck-chip"
    disabled={disabled}
    onClick={onToggle}
    style={{
      flex:"0 0 auto",padding:"4px 6px",fontSize:11,lineHeight:"15px",textAlign:"center",
      background:only?C.chipOn:C.step,
      color:only?C.chipOnText:C.stepText,
      border:only?"1px solid "+C.accentStrong:"1px solid "+C.stepBorder,
    }}
  ><span style={{display:"inline-block",minWidth:52}}>{only?"Fractured":"Any"}</span></DialogButton>;
}
