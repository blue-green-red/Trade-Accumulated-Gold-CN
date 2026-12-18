import { test } from "node:test";
import assert from "node:assert/strict";

test("shortcuts resolve once, bank tabs preserve history and account navigation resets to holdings", async () => {
  const stack = [];
  let changed;
  globalThis.location = { hash: "#me" };
  globalThis.window = {
    scrollTo() {},
    addEventListener(name, callback) {
      if (name === "hashchange") changed = callback;
    },
  };
  globalThis.localStorage = { getItem: () => null, setItem() {} };
  let index = 0;
  globalThis.history = {
    pushState(state, _, hash) {
      index++;
      stack.length = index;
      this.replaceState(state, _, hash);
    },
    replaceState(state, _, hash) {
      this.state = structuredClone(state);
      location.hash = hash;
      stack[index] = { state: this.state, hash };
    },
    go(delta) {
      index += delta;
      this.state = stack[index].state;
      location.hash = stack[index].hash;
      changed();
    },
  };
  history.replaceState(null, "", "#me");
  const {
    accountSection,
    currentPage,
    entryFor,
    navigate,
    openAccount,
    openBank,
    resolveAccount,
    returnFromAccount,
  } = await import("../src/composables/dashboard.js");
  openAccount("orders");
  assert.equal(entryFor("strategies"), entryFor("strategies", "live"));
  resolveAccount("minsheng");
  assert.equal(location.hash, "#strategies/live/minsheng/orders");
  openAccount("orders");
  assert.equal(index, 1);
  openBank("zheshang", accountSection.value);
  assert.equal(location.hash, "#strategies/live/zheshang/orders");
  navigate("strategies");
  assert.equal(location.hash, "#strategies/live/zheshang/holdings");
  history.go(-1);
  assert.equal(accountSection.value, "orders");
  history.go(1);
  assert.equal(accountSection.value, "holdings");
  returnFromAccount();
  assert.equal(currentPage.value, "me");
  navigate("overview");
  openBank("zheshang", "advice");
  assert.deepEqual(history.state.accountOrigin, { page: "overview", steps: 1 });
  navigate("ai");
  navigate("strategies");
  assert.equal(accountSection.value, "holdings");
  assert.equal(history.state.accountOrigin.page, "ai");
});
