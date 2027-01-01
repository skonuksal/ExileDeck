import assert from "node:assert/strict";
import { test } from "node:test";
import { tradeSearchUrl } from "./src/trade/link.ts";

const base = "https://www.pathofexile.com/trade2/search/poe2/";

test("links to the league the search ran in", () => {
  assert.equal(tradeSearchUrl({ league: "Standard", id: "H4sI-a_b" }), base + "Standard/H4sI-a_b");
});

test("encodes league names with spaces and special characters", () => {
  assert.equal(tradeSearchUrl({ league: "HC Some League (PL1/2)", id: "x" }), base + "HC%20Some%20League%20(PL1%2F2)/x");
});
