import test from "node:test";
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";

globalThis.crypto ||= webcrypto;
const { default: worker, verifyInitData, saveObservedMember } = await import("../src/index.js");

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

test("records only a non-bot member observed in a group update", async () => {
  const statements = [];
  const db = {
    prepare(sql) {
      if (sql.startsWith("SELECT status FROM bot_groups")) {
        return { bind() { return { async first() { return null; } }; } };
      }
      return {
        bind(...values) {
          return {
            async run() { statements.push({ sql, values }); return { success: true }; },
          };
        },
      };
    },
  };
  await saveObservedMember(db, { id: -100123, type: "supergroup", title: "Test Group" }, {
    id: 777, is_bot: false, first_name: "Observed", username: "observed_user",
  });
  assert.equal(statements.length, 3);
  assert.match(statements[1].sql, /INSERT INTO bot_settings/);
  assert.match(statements[2].sql, /INSERT INTO members/);
  assert.equal(statements[2].values[0], -100123);
  assert.equal(statements[2].values[1], 777);
});

test("does not record users from private chats or bot accounts", async () => {
  let calls = 0;
  const db = { prepare() { calls++; throw new Error("must not write"); } };
  await saveObservedMember(db, { id: 777, type: "private" }, { id: 777, is_bot: false });
  await saveObservedMember(db, { id: -100123, type: "supergroup" }, { id: 888, is_bot: true });
  assert.equal(calls, 0);
});

test("health endpoint responds without Telegram secrets", async () => {
  const response = await worker.fetch(new Request("https://nova.example/health"), {});
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true, service: "Nova Cloudflare Worker" });
});


test("Owner can register the Test Bot webhook using the Worker-held secrets", async () => {
  const raw = await signedInitData("test-token");
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    calls.push({ url: String(url), body: JSON.parse(options.body) });
    return new Response(JSON.stringify({ ok: true, result: true }), {
      status: 200, headers: { "content-type": "application/json" },
    });
  };
  const db = { prepare() { return { bind() { return { async run() { return { success: true }; } }; } }; } };
  try {
    const response = await worker.fetch(new Request("https://nova.example/team/api/telegram/webhook/setup", {
      method: "POST",
      headers: { "X-Telegram-Init-Data": raw, "content-type": "application/json" },
      body: "{}",
    }), {
      DB: db, TELEGRAM_BOT_TOKEN: "test-token", TELEGRAM_WEBHOOK_SECRET: "safe_test_secret-123",
      NOVA_OWNER_ID: "123456789",
    });
    const data = await response.json();
    assert.equal(response.status, 200);
    assert.equal(data.ok, true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "https://api.telegram.org/bottest-token/setWebhook");
    assert.equal(calls[0].body.url, "https://nova.example/telegram/webhook");
    assert.equal(calls[0].body.secret_token, "safe_test_secret-123");
    assert.equal(calls[0].body.drop_pending_updates, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("webhook rejects requests without the configured Telegram secret", async () => {
  const response = await worker.fetch(new Request("https://nova.example/telegram/webhook", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ update_id: 1 }),
  }), { TELEGRAM_WEBHOOK_SECRET: "expected" });
  assert.equal(response.status, 401);
});


test("registers a group automatically when Telegram reports the bot was added", async () => {
  const statements = [];
  const db = {
    prepare(sql) {
      if (sql.startsWith("SELECT status FROM bot_groups")) {
        return { bind() { return { async first() { return null; } }; } };
      }
      return { bind(...values) { return { async run() { statements.push({ sql, values }); return { success: true }; } }; } };
    },
  };
  const { handleUpdate } = await import("../src/index.js");
  await handleUpdate({ DB: db }, {
    my_chat_member: {
      chat: { id: -100555, type: "supergroup", title: "Auto Discovered", username: "auto_discovered" },
      new_chat_member: { status: "member" },
    },
  });
  assert.equal(statements.length, 2);
  assert.match(statements[0].sql, /INSERT INTO bot_groups/);
  assert.match(statements[1].sql, /INSERT INTO bot_settings/);
  assert.equal(statements[0].values[0], -100555);
  assert.equal(statements[0].values[1], "Auto Discovered");
  assert.equal(statements[0].values[4], "active");
});

test("signed scan client can retrieve bot-registered groups automatically", async () => {
  const secret = "test-nova-scan-secret-with-more-than-32-chars";
  const body = "{}";
  const timestamp = String(Math.floor(Date.now() / 1000));
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const digest = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(timestamp + "." + body)));
  const signature = toHex(digest);
  const db = {
    prepare(sql) {
      assert.match(sql, /FROM bot_groups WHERE status='active'/);
      return { async all() { return { results: [{ chat_id: -100555, title: "Auto Discovered", type: "supergroup", username: "auto_discovered" }] }; } };
    },
  };
  const response = await worker.fetch(new Request("https://nova.example/bridge/mtproto-scan/groups", {
    method: "POST",
    headers: { "content-type": "application/json", "X-Nova-Scan-Timestamp": timestamp, "X-Nova-Scan-Signature": signature },
    body,
  }), { DB: db, NOVA_SCAN_SECRET: secret });
  const data = await response.json();
  assert.equal(response.status, 200);
  assert.equal(data.groups.length, 1);
  assert.equal(data.groups[0].chat_id, -100555);
});

async function signedScanRequest(path, payload, secret) {
  const body = JSON.stringify(payload);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const digest = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(timestamp + "." + body)));
  return new Request("https://nova.example" + path, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "X-Nova-Scan-Timestamp": timestamp,
      "X-Nova-Scan-Signature": toHex(digest),
    },
    body,
  });
}

test("Owner can retrieve scoped activity analytics without changing stored data", async () => {
  const raw = await signedInitData("test-token");
  const db = {
    prepare(sql) {
      if (sql.includes("FROM bot_groups WHERE status='active'")) {
        return { async all() { return { results: [{ chat_id: -100123, title: "Test Group" }] }; } };
      }
      if (sql.includes("FROM activity_counts WHERE chat_id IN") && sql.includes("GROUP BY day")) {
        return { bind(...values) { assert.deepEqual(values, [-100123, "-6 days"]); return { async all() { return { results: [{ day: "2027-01-01", messages: 12, active_members: 3 }] }; } }; } };
      }
      if (sql.includes("COUNT(DISTINCT user_id) AS n FROM activity_counts")) {
        return { bind(...values) { assert.deepEqual(values, [-100123, "-6 days"]); return { async first() { return { n: 3 }; } }; } };
      }
      if (sql.includes("GROUP BY user_id,name")) {
        return { bind(...values) { assert.deepEqual(values, [-100123, "-6 days"]); return { async all() { return { results: [{ user_id: 7, name: "A", messages: 8, active_days: 2 }] }; } }; } };
      }
      if (sql.includes("LEFT JOIN activity_counts")) {
        return { bind(...values) { assert.deepEqual(values, ["-6 days", -100123]); return { async all() { return { results: [{ chat_id: -100123, title: "Test Group", messages: 12, active_members: 3 }] }; } }; } };
      }
      throw new Error("Unexpected SQL: " + sql);
    },
  };
  const response = await worker.fetch(new Request("https://nova.example/team/api/analytics?group_id=all&days=7", {
    headers: { "X-Telegram-Init-Data": raw },
  }), { DB: db, TELEGRAM_BOT_TOKEN: "test-token", NOVA_OWNER_ID: "123456789" });
  const data = await response.json();
  assert.equal(response.status, 200);
  assert.equal(data.days, 7);
  assert.equal(data.daily[0].messages, 12);
  assert.equal(data.active_members_total, 3);\n  assert.equal(data.top_members[0].user_id, 7);
  assert.equal(data.groups[0].title, "Test Group");
});

test("signed scanner receives only pending queued groups", async () => {
  const secret = "test-nova-scan-secret-with-more-than-32-chars";
  const db = {
    prepare(sql) {
      assert.match(sql, /FROM bot_settings q JOIN bot_groups g/);
      return { async all() { return { results: [{
        key: "mtproto_scan:-100555",
        value: JSON.stringify({ status: "pending", next_attempt_at: new Date(Date.now() - 1000).toISOString() }),
        chat_id: -100555, title: "Queued Group", type: "supergroup", username: "queued_group",
      }] }; } };
    },
  };
  const request = await signedScanRequest("/bridge/mtproto-scan/pending", {}, secret);
  const response = await worker.fetch(request, { DB: db, NOVA_SCAN_SECRET: secret });
  const data = await response.json();
  assert.equal(response.status, 200);
  assert.equal(data.groups.length, 1);
  assert.equal(data.groups[0].chat_id, -100555);
});

test("successful scan result removes its queue row", async () => {
  const secret = "test-nova-scan-secret-with-more-than-32-chars";
  const calls = [];
  const db = {
    prepare(sql) {
      if (sql.startsWith("SELECT value FROM bot_settings")) {
        return { bind(key) { return { async first() { return { value: JSON.stringify({ status: "pending", attempts: 0 }) }; } }; } };
      }
      if (sql.startsWith("DELETE FROM bot_settings")) {
        return { bind(key) { return { async run() { calls.push({ sql, key }); return { success: true }; } }; } };
      }
      throw new Error("Unexpected SQL: " + sql);
    },
  };
  const request = await signedScanRequest("/bridge/mtproto-scan/result", {
    group_id: -100555, success: true, error: "",
  }, secret);
  const response = await worker.fetch(request, { DB: db, NOVA_SCAN_SECRET: secret });
  const data = await response.json();
  assert.equal(response.status, 200);
  assert.equal(data.completed, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].key, "mtproto_scan:-100555");
});
