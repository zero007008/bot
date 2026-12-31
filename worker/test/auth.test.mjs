import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";

globalThis.crypto ||= webcrypto;
const { verifyInitData } = await import("../src/index.js");

async function sign(keyBytes, value) {
  const key = await crypto.subtle.importKey("raw", keyBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(value)));
}
const toHex = (bytes) => [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");

async function signedInitData(token, authDate = Math.floor(Date.now() / 1000)) {
  const params = new URLSearchParams();
  params.set("auth_date", String(authDate));
  params.set("query_id", "test-query");
  params.set("user", JSON.stringify({ id: 123456789, first_name: "Test", username: "tester" }));
  const check = [...params.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)).map(([k, v]) => `${k}=${v}`).join("\n");
  const secret = await sign(new TextEncoder().encode("WebAppData"), token);
  params.set("hash", toHex(await sign(secret, check)));
  return params.toString();
}

test("accepts a valid recent Telegram initData signature", async () => {
  const raw = await signedInitData("test-token");
  const result = await verifyInitData(raw, "test-token");
  assert.equal(result.user.id, 123456789);
  assert.equal(result.user.username, "tester");
});

test("rejects a modified Telegram initData signature", async () => {
  const raw = await signedInitData("test-token");
  const result = await verifyInitData(raw.replace("tester", "attacker"), "test-token");
  assert.equal(result.error, "Invalid Telegram signature.");
});

test("rejects an expired Telegram initData payload", async () => {
  const old = Math.floor(Date.now() / 1000) - 3700;
  const result = await verifyInitData(await signedInitData("test-token", old), "test-token");
  assert.equal(result.error, "Telegram session expired. Reopen the Mini App from Nova.");
});
