// The search the trade API ran for the shown result: its id and the league it was sent to.
export type TradeSearch={league:string,id:string};

export function tradeSearchUrl({league,id}:TradeSearch):string{
  return `https://www.pathofexile.com/trade2/search/poe2/${encodeURIComponent(league)}/${encodeURIComponent(id)}`;
}
