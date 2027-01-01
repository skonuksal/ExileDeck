import {DropdownItem,PanelSectionRow as Row} from "@decky/ui";
import {useState} from "react";
import {STYLE_OPTIONS,overlayStyle,saveOverlayStyle} from "./styles";

export function StyleSetting(){
  const [style,setStyle]=useState(overlayStyle);
  return <Row><DropdownItem
    label="Overlay style"
    description="Look of the price-check window"
    layout="below"
    selectedOption={style}
    rgOptions={STYLE_OPTIONS}
    onChange={({data})=>{setStyle(data);saveOverlayStyle(data)}}
  /></Row>;
}
