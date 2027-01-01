/** Texts for values shown at 20% quality and with runes in the empty sockets. */
type PotentialItem={quality?:number,quality_potential?:boolean,rune_potential?:number};
type PotentialRow={label:string,current?:number,potential?:number,potential_note?:string};

export function hasPotential(item:PotentialItem){return !!item.quality_potential || !!item.rune_potential}

export function hasRunes(e:PotentialRow){return !!e.potential_note}

export function runeLabel(e:PotentialRow){
  return `${e.label.split(":")[0]}: ${e.potential} (${e.potential_note}, now ${e.current})`;
}

export function potentialChip(item:PotentialItem,on:boolean){
  const runes=item.rune_potential??0;
  const quality=`Quality: ${item.quality??0}% current`;
  if(!runes)return on?"Quality: 20% potential":quality;
  const count=`${runes} rune${runes>1?"s":""}`;
  if(!item.quality_potential)return on?`Sockets: ${count} potential`:"Sockets: empty";
  return on?`Potential: 20% quality + ${count}`:`${quality}, no runes`;
}
