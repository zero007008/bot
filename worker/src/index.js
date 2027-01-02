const ROLE_LABELS = {
  owner: "Owner",
  admin: "Admin",
  channel_manager: "Channel Manager",
  group_manager: "Group Manager",
  moderator: "Moderator",
};
const ASSIGNABLE_ROLES = new Set(["admin", "channel_manager", "group_manager", "moderator"]);
const SYSTEM_PROMPT = `You are Nova, the AI assistant inside Mention Bot.
Reply in the language the user uses: Burmese, English, or a natural mix.
When replying in Burmese, use natural Myanmar Unicode, familiar wording, and clear explanations.
Refer to yourself as “ကျွန်မ” only when natural. Avoid “ငါ” and “မင်း”.
Be polite, direct, concise, and accurate. Never invent facts or claim an action succeeded when it did not.`;

const json = (data, status = 200, headers = {}) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...headers },
  });
const now = () => new Date().toISOString();
const dayKey = () => new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Yangon", year: "numeric", month: "2-digit", day: "2-digit",
}).format(new Date());
const clean = (value, max = 2000) => String(value ?? "").trim().slice(0, max);
const isGroup = (chat) => chat && (chat.type === "group" || chat.type === "supergroup");

async function hmac(keyBytes, data) {
  const key = await crypto.subtle.importKey("raw", keyBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(data)));
}
function hex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}
function safeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}
async function verifyInitData(raw, token) {
  if (!raw || !token) return { error: "Telegram Mini App authentication is not configured." };
  try {
    const params = new URLSearchParams(raw);
    const supplied = params.get("hash") || "";
    if (!supplied) return { error: "Missing Telegram signature." };
    params.delete("hash");
    const entries = [...params.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    const check = entries.map(([k, v]) => `${k}=${v}`).join("\n");
    const secret = await hmac(new TextEncoder().encode("WebAppData"), token);
    const expected = hex(await hmac(secret, check));
    if (!safeEqual(expected, supplied.toLowerCase())) return { error: "Invalid Telegram signature." };
    const authDate = Number(params.get("auth_date") || 0);
    const age = Math.floor(Date.now() / 1000) - authDate;
    if (!Number.isFinite(authDate) || age < -60 || age > 3600) return { error: "Telegram session expired. Reopen the Mini App from Nova." };
    const user = JSON.parse(params.get("user") || "{}");
    const id = Number(user.id);
    if (!Number.isSafeInteger(id) || id <= 0) return { error: "Telegram user identity is missing." };
    return { user: { id, name: [user.first_name, user.last_name].filter(Boolean).join(" ") || String(id), username: user.username || "" } };
  } catch {
    return { error: "Invalid Telegram session data." };
  }
}
async function roleFor(db, userId, env) {
  if (Number(env.NOVA_OWNER_ID) === userId && userId > 0) return "owner";
  const row = await db.prepare("SELECT role FROM team_roles WHERE user_id=?").bind(userId).first();
  return row?.role || "member";
}
async function authorize(request, env, allowed) {
  const result = await verifyInitData(request.headers.get("X-Telegram-Init-Data") || "", env.TELEGRAM_BOT_TOKEN);
  if (result.error) return { response: json({ ok: false, error: result.error }, 401) };
  if (!Number(env.NOVA_OWNER_ID)) return { response: json({ ok: false, error: "Set NOVA_OWNER_ID in Worker secrets before enabling Team Management." }, 503) };
  const role = await roleFor(env.DB, result.user.id, env);
  if (!allowed.includes(role)) return { response: json({ ok: false, error: "You do not have permission for this action." }, 403) };
  return { user: result.user, role };
}
async function audit(db, actor, action, targetType = "", targetId = "", details = {}) {
  await db.prepare("INSERT INTO team_audit_logs(actor_user_id,action,target_type,target_id,details_json,created_at) VALUES(?,?,?,?,?,?)")
    .bind(actor, action, targetType, String(targetId), JSON.stringify(details).slice(0, 4000), now()).run();
}
async function telegram(env, method, payload = {}) {
  if (!env.TELEGRAM_BOT_TOKEN) throw new Error("Telegram bot token is not configured.");
  const response = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload),
  });
  const data = await response.json();
  if (!response.ok || !data.ok) throw new Error(data.description || `Telegram API HTTP ${response.status}`);
  return data.result;
}
async function sendText(env, chatId, text, extra = {}) {
  return telegram(env, "sendMessage", { chat_id: chatId, text: String(text).slice(0, 4096), ...extra });
}
async function broadcastToActiveGroups(env, sendOne, skipChatId = 0) {
  const groups = (await env.DB.prepare("SELECT chat_id,title FROM bot_groups WHERE status='active' ORDER BY title COLLATE NOCASE").all()).results || [];
  if (!groups.length) throw new Error("Nova ချိတ်ဆက်ထားတဲ့ Active Group မရှိသေးပါ။");
  const results = [];
  for (const group of groups) {
    if (Number(skipChatId) === Number(group.chat_id)) { results.push({ chat_id: group.chat_id, title: group.title || String(group.chat_id), ok: true, skipped: true }); continue; }
    try { const messageId = await sendOne(group.chat_id); results.push({ chat_id: group.chat_id, title: group.title || String(group.chat_id), ok: true, message_id: messageId }); }
    catch (error) { results.push({ chat_id: group.chat_id, title: group.title || String(group.chat_id), ok: false, error: String(error.message || error).slice(0, 180) }); }
  }
  return results;
}
async function enqueueMtprotoScan(db, chatId, stamp = now()) {
  const key = "mtproto_scan:" + String(chatId);
  const value = JSON.stringify({
    status: "pending",
    attempts: 0,
    requested_at: stamp,
    next_attempt_at: stamp,
  });
  await db.prepare(`INSERT INTO bot_settings(key,value,updated_at) VALUES(?,?,?)
    ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at`)
    .bind(key, value, stamp).run();
}
async function upsertGroup(db, chat, status = "active") {
  const existing = await db.prepare("SELECT status FROM bot_groups WHERE chat_id=?").bind(chat.id).first();
  const stamp = now();
  await db.prepare(`INSERT INTO bot_groups(chat_id,title,type,username,status,added_at,last_seen)
    VALUES(?,?,?,?,?,?,?)
    ON CONFLICT(chat_id) DO UPDATE SET
      title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE bot_groups.title END,
      type=excluded.type,
      username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE bot_groups.username END,
      status=excluded.status,last_seen=excluded.last_seen`)
    .bind(chat.id, chat.title || "", chat.type || "supergroup", chat.username || "", status, stamp, stamp).run();
  if (status === "active" && (!existing || existing.status !== "active")) {
    await enqueueMtprotoScan(db, chat.id, stamp);
  }
}
async function saveObservedMember(db, chat, user) {
  if (!isGroup(chat) || !user || user.is_bot || !Number(user.id)) return;
  await upsertGroup(db, chat);
  const stamp = now();
  const name = [user.first_name, user.last_name].filter(Boolean).join(" ") || user.username || String(user.id);
  await db.prepare(`INSERT INTO members(chat_id,user_id,name,username,first_name,last_name,is_bot,source,first_seen,last_seen)
    VALUES(?,?,?,?,?,?,0,'bot_api',?,?)
    ON CONFLICT(chat_id,user_id) DO UPDATE SET
      name=excluded.name,username=excluded.username,first_name=excluded.first_name,
      last_name=excluded.last_name,last_seen=excluded.last_seen,source='bot_api'`)
    .bind(chat.id, user.id, name, user.username || "", user.first_name || "", user.last_name || "", stamp, stamp).run();
}
function utf16Slice(value, offset, length) {
  const units = [...value];
  let pos = 0, start = 0, end = value.length;
  for (let i = 0; i < units.length; i++) {
    const width = units[i].length;
    if (pos === offset) start = i;
    if (pos === offset + length) { end = i; break; }
    pos += width;
  }
  return units.slice(start, end).join("");
}
async function recordMentions(db, message, chat, sender, day) {
  const text = message.text || message.caption || "";
  const entities = [...(message.entities || []), ...(message.caption_entities || [])];
  for (const entity of entities) {
    if (!["mention", "text_mention"].includes(entity.type)) continue;
    const target = entity.user || null;
    const mentionText = utf16Slice(text, entity.offset || 0, entity.length || 0);
    const targetName = target ? [target.first_name, target.last_name].filter(Boolean).join(" ") : mentionText;
    await db.prepare(`INSERT INTO group_mention_activity(chat_id,message_id,day,actor_user_id,actor_name,target_user_id,target_name,mention_type,created_at)
      VALUES(?,?,?,?,?,?,?,?,?)`)
      .bind(chat.id, message.message_id, day, sender.id, [sender.first_name, sender.last_name].filter(Boolean).join(" ") || sender.username || String(sender.id),
        target?.id || null, targetName || "", entity.type, message.date ? new Date(message.date * 1000).toISOString() : now()).run();
  }
}
async function isAdmin(env, chatId, userId) {
  if (userId === Number(env.NOVA_OWNER_ID)) return true;
  const role = await roleFor(env.DB, userId, env);
  if (["admin", "owner"].includes(role)) return true;
  try {
    const member = await telegram(env, "getChatMember", { chat_id: chatId, user_id: userId });
    return ["creator", "administrator"].includes(member.status);
  } catch { return false; }
}
async function askNova(env, chatId, userId, prompt) {
  if (!env.AI) throw new Error("Workers AI binding is not configured.");
  const history = await env.DB.prepare("SELECT role,content FROM ai_history WHERE chat_id=? ORDER BY id DESC LIMIT 12")
    .bind(chatId).all();
  const messages = [{ role: "system", content: SYSTEM_PROMPT },
    ...(history.results || []).reverse().map((row) => ({ role: row.role, content: row.content.slice(0, 3000) })),
    { role: "user", content: prompt.slice(0, 12000) }];
  const model = env.AI_MODEL || "@cf/meta/llama-3.3-70b-instruct-fp8-fast";
  const result = await env.AI.run(model, { messages, max_tokens: 1200 });
  const answer = String(result?.response || result?.choices?.[0]?.message?.content || "").trim();
  if (!answer) throw new Error("Workers AI returned an empty response.");
  const stamp = now();
  await env.DB.batch([
    env.DB.prepare("INSERT INTO ai_history(user_id,chat_id,role,content,provider,model,created_at) VALUES(?,?,'user',?,'cloudflare',?,?)")
      .bind(userId, chatId, prompt.slice(0, 12000), model, stamp),
    env.DB.prepare("INSERT INTO ai_history(user_id,chat_id,role,content,provider,model,created_at) VALUES(?,?,'assistant',?,'cloudflare',?,?)")
      .bind(userId, chatId, answer.slice(0, 12000), model, stamp),
    env.DB.prepare("DELETE FROM ai_history WHERE chat_id=? AND id NOT IN (SELECT id FROM ai_history WHERE chat_id=? ORDER BY id DESC LIMIT 40)")
      .bind(chatId, chatId),
  ]);
  return answer;
}
async function sendMentions(env, chatId) {
  const rows = await env.DB.prepare("SELECT user_id,name FROM members WHERE chat_id=? AND is_bot=0 ORDER BY last_seen DESC LIMIT 500")
    .bind(chatId).all();
  if (!rows.results?.length) return 0;
  let chunk = "Attention everyone!\n\n", sent = 0;
  for (const row of rows.results) {
    const item = `<a href="tg://user?id=${row.user_id}">${String(row.name || row.user_id).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]))}</a> `;
    if (chunk.length + item.length > 3600) {
      await sendText(env, chatId, chunk, { parse_mode: "HTML" }); sent++; chunk = "";
    }
    chunk += item;
  }
  if (chunk.trim()) { await sendText(env, chatId, chunk, { parse_mode: "HTML" }); sent++; }
  return rows.results.length;
}
async function processCommand(env, message, chat, user, command, args) {
  const chatId = chat.id;
  if (command === "start" || command === "help") {
    if (!env.TEAM_APP_URL || !/^https:\/\//i.test(env.TEAM_APP_URL)) {
      await sendText(env, chatId, "Nova ကို စတင်အသုံးပြုနိုင်ပါပြီ။ Team Dashboard link ကို configure လုပ်ပြီးမှ ဖွင့်နိုင်ပါမယ်။");
      return;
    }
    await sendText(env, chatId, "မင်္ဂလာပါ။ Nova Team Dashboard ကိုဖွင့်နိုင်ပါတယ်။", {
      reply_markup: { inline_keyboard: [[{ text: "Open Team Dashboard", web_app: { url: env.TEAM_APP_URL } }]] },
    });
  } else if (command === "myid") {
    await sendText(env, chatId, `Telegram ID: ${user.id}`);
  } else if (command === "setgroup") {
    if (!isGroup(chat) || !(await isAdmin(env, chatId, user.id))) {
      await sendText(env, chatId, "Group admin များသာ /setgroup ကို အသုံးပြုနိုင်ပါတယ်။"); return;
    }
    await upsertGroup(env.DB, chat);
    await env.DB.prepare("INSERT INTO bot_settings(key,value,updated_at) VALUES('group_chat_id',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at")
      .bind(String(chatId), now()).run();
    await sendText(env, chatId, "ဒီ Group ကို Nova အတွက် မှတ်သားပြီးပါပြီ။");
  } else if (command === "status") {
    const groups = await env.DB.prepare("SELECT COUNT(*) AS n FROM bot_groups WHERE status='active'").first();
    const members = await env.DB.prepare("SELECT COUNT(*) AS n FROM members").first();
    await sendText(env, chatId, `Nova Worker active. Groups: ${groups?.n || 0}. Bot API-observed memberships: ${members?.n || 0}.`);
  } else if (command === "members" || command === "syncmembers") {
    const counts = await env.DB.prepare("SELECT COUNT(*) AS total,SUM(CASE WHEN source='telethon' THEN 1 ELSE 0 END) AS telethon,SUM(CASE WHEN source='bot_api' THEN 1 ELSE 0 END) AS bot_api FROM members WHERE chat_id=?").bind(chatId).first();
    await sendText(env, chatId, `ဒီ Group Member စာရင်း\nTotal: ${counts?.total || 0}\nTelethon Full Scan: ${counts?.telethon || 0}\nBot API observed: ${counts?.bot_api || 0}`);
  } else if (command === "all") {
    const count = await sendMentions(env, chatId);
    await sendText(env, chatId, `Nova Database ထဲရှိ Member စာရင်းမှ ${count} ယောက်ကို mention လုပ်ထားပါတယ်။`);
  } else if (command === "broadcast") {
    if (!(await isAdmin(env, chatId, user.id))) { await sendText(env, chatId, "Owner/Admin များသာ Broadcast ပို့နိုင်ပါတယ်။"); return; }
    const replied = message.reply_to_message;
    if (!replied?.message_id) { await sendText(env, chatId, "အသုံးပြုပုံ: ပို့ချင်တဲ့ စာ/ဓာတ်ပုံ/ဖိုင်ကို Reply လုပ်ပြီး /broadcast လို့ပို့ပါ။\nချိတ်ဆက်ထားတဲ့ Active Group အားလုံးကို ပို့ပေးပါမယ်။"); return; }
    const results = await broadcastToActiveGroups(env, async (targetId) => {
      const copied = await telegram(env, "copyMessage", { chat_id: targetId, from_chat_id: chatId, message_id: replied.message_id });
      return copied.message_id;
    }, isGroup(chat) ? chatId : 0);
    const sent = results.filter((r) => r.ok && !r.skipped).length, skipped = results.filter((r) => r.skipped).length, failed = results.filter((r) => !r.ok);
    await audit(env.DB, user.id, "broadcast_sent", "telegram_groups", "all_active", { source_chat_id: chatId, source_message_id: replied.message_id, sent, failed: failed.map((r) => ({ chat_id: r.chat_id, error: r.error })) });
    const details = failed.slice(0, 5).map((r) => "• " + r.title + ": " + r.error).join("\n");
    await sendText(env, chatId, "Broadcast ပြီးပါပြီ။\nပို့ပြီး: " + sent + "\nမူရင်း Group မှာ ရှိပြီးသား: " + skipped + (failed.length ? "\nမအောင်မြင်: " + failed.length + "\n" + details : ""));
  } else if (command === "save") {
    if (!(await isAdmin(env, chatId, user.id))) { await sendText(env, chatId, "Group Admin/Owner များသာ /save ကို အသုံးပြုနိုင်ပါတယ်။"); return; }
    const original = message.reply_to_message;
    if (!original?.message_id) { await sendText(env, chatId, "သိမ်းချင်တဲ့ Message ကို Reply လုပ်ပြီး /save လို့ပို့ပါ။"); return; }
    const media = original.photo?.at(-1) || original.document || original.video || original.animation || original.audio || original.voice || original.video_note || original.sticker || null;
    const contentType = original.photo ? "photo" : original.document ? "document" : original.video ? "video" : original.animation ? "animation" : original.audio ? "audio" : original.voice ? "voice" : original.video_note ? "video_note" : original.sticker ? "sticker" : original.text ? "text" : "message";
    const sender = original.from || {};
    const savedByName = [user.first_name, user.last_name].filter(Boolean).join(" ") || user.username || String(user.id);
    const senderName = [sender.first_name, sender.last_name].filter(Boolean).join(" ") || sender.username || (sender.id ? String(sender.id) : "Unknown");
    const groupTitle = chat.title || chat.username || "Private chat";
    const savedAt = now();
    const result = await env.DB.prepare(`INSERT INTO saved_messages
      (id,chat_id,message_id,group_title,sender_id,sender_name,sender_username,content_type,text_content,file_id,file_unique_id,original_date,saved_by,saved_by_name,saved_at)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(chat_id,message_id) DO NOTHING`)
      .bind(crypto.randomUUID(), chatId, original.message_id, groupTitle, sender.id || null, senderName, sender.username || "",
        contentType, clean(original.text || original.caption || "", 4000), media?.file_id || "", media?.file_unique_id || "",
        original.date ? new Date(original.date * 1000).toISOString() : "", user.id, savedByName, savedAt).run();
    const inserted = Number(result?.meta?.changes || 0) > 0;
    await audit(env.DB, user.id, inserted ? "message_saved" : "message_save_duplicate", "saved_message", chatId + ":" + original.message_id, { content_type: contentType });
    await sendText(env, chatId, inserted ? "Message ကို Database ထဲ သိမ်းပြီးပါပြီ။ Dashboard ရဲ့ Saved Messages မှာ ကြည့်နိုင်ပါတယ်။" : "ဒီ Message ကို အရင်က သိမ်းပြီးသားပါ။");
  } else if (command === "autosave") {
    if (!(await isAdmin(env, chatId, user.id))) { await sendText(env, chatId, "Admin များသာ အသုံးပြုနိုင်ပါတယ်။"); return; }
    const enabled = args.toLowerCase() === "on";
    await env.DB.prepare("INSERT INTO bot_settings(key,value,updated_at) VALUES('auto_save_enabled',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at")
      .bind(enabled ? "true" : "false", now()).run();
    await sendText(env, chatId, enabled ? "Auto-save ဖွင့်ပြီးပါပြီ။" : "Auto-save ပိတ်ပြီးပါပြီ။");
  } else if (command === "activity/members" || (command === "activity" && args.trim().toLowerCase() === "members")) {
    if (!isGroup(chat)) { await sendText(env, chatId, "ဒီ command ကို Group ထဲမှာ အသုံးပြုပါ။"); return; }
    const day = dayKey();
    const totals = await env.DB.prepare("SELECT COALESCE(SUM(message_count),0) AS messages,COUNT(DISTINCT user_id) AS people FROM activity_counts WHERE chat_id=? AND day=?")
      .bind(chatId, day).first();
    const totalMessages = Number(totals?.messages || 0);
    if (!totalMessages) { await sendText(env, chatId, "ဒီနေ့ Activity Message မရှိသေးပါ။"); return; }
    const rows = (await env.DB.prepare(`SELECT a.user_id,a.name,COALESCE(m.username,'') AS username,
        SUM(a.message_count) AS messages
      FROM activity_counts a
      LEFT JOIN members m ON m.chat_id=a.chat_id AND m.user_id=a.user_id
      WHERE a.chat_id=? AND a.day=?
      GROUP BY a.user_id,a.name,m.username
      ORDER BY messages DESC,a.name COLLATE NOCASE
      LIMIT 20`).bind(chatId, day).all()).results || [];
    const lines = rows.map((row, index) => {
      const sender = row.username ? "@" + row.username : (row.name || String(row.user_id));
      const count = Number(row.messages || 0);
      const percent = (count / totalMessages * 100).toFixed(1);
      return `${index + 1}. ${sender} — ${count} messages (${percent}%)`;
    });
    await sendText(env, chatId, `ဒီနေ့ Member Activity (Yangon)\nAll Messages: ${totalMessages}\nActive Members: ${totals?.people || 0}\n\n${lines.join("\n")}\n\nTop ${rows.length} members`);
  } else if (command === "activity") {
    const day = dayKey();
    const totals = await env.DB.prepare("SELECT COALESCE(SUM(message_count),0) AS messages,COUNT(DISTINCT user_id) AS people FROM activity_counts WHERE chat_id=? AND day=?")
      .bind(chatId, day).first();
    await sendText(env, chatId, `ဒီနေ့ Activity (Yangon)\nMessages: ${totals?.messages || 0}\nActive members: ${totals?.people || 0}`);
  } else if (command === "ask") {
    const answer = await askNova(env, chatId, user.id, args);
    await sendText(env, chatId, answer);
  } else if (command === "poll") {
    if (!(await isAdmin(env, chatId, user.id))) { await sendText(env, chatId, "Poll ဖန်တီးခွင့်ကို Group Admin များသာ အသုံးပြုနိုင်ပါတယ်။"); return; }
    const parts = args.split("|").map((x) => x.trim()).filter(Boolean);
    if (parts.length < 3 || parts.length > 11) { await sendText(env, chatId, "အသုံးပြုပုံ: /poll မေးခွန်း | ရွေးချယ်စရာ ၁ | ရွေးချယ်စရာ ၂"); return; }
    await telegram(env, "sendPoll", { chat_id: chatId, question: parts[0].slice(0, 300), options: parts.slice(1).map((x) => x.slice(0, 100)), is_anonymous: true });
  } else {
    await sendText(env, chatId, "ဒီ command ကို Worker migration ထဲမှာ မထည့်ရသေးပါ။ /help ကို သုံးပါ။");
  }
}
async function handleUpdate(env, update) {
  if (update.my_chat_member) {
    const change = update.my_chat_member;
    if (!isGroup(change.chat)) return;
    const status = change.new_chat_member?.status;
    await upsertGroup(env.DB, change.chat, ["left", "kicked"].includes(status) ? "inactive" : "active");
    return;
  }
  const message = update.message || update.edited_message;
  if (!message?.chat) return;
  const chat = message.chat;
  const user = message.from;
  if (isGroup(chat)) await upsertGroup(env.DB, chat);
  if (isGroup(chat) && message.new_chat_members) {
    for (const member of message.new_chat_members) await saveObservedMember(env.DB, chat, member);
  }
  if (isGroup(chat) && user && !user.is_bot) {
    await saveObservedMember(env.DB, chat, user);
    const text = message.text || message.caption || "";
    const day = dayKey();
    // Mention entities must be recorded for commands and ordinary messages alike.
    // Telegram sends @mentions and text_mention targets in message entities.
    await recordMentions(env.DB, message, chat, user, day);
    if (!text.startsWith("/")) {
      await env.DB.prepare(`INSERT INTO activity_counts(chat_id,user_id,day,name,message_count)
        VALUES(?,?,?,?,1) ON CONFLICT(chat_id,user_id,day) DO UPDATE SET name=excluded.name,message_count=activity_counts.message_count+1`)
        .bind(chat.id, user.id, day, [user.first_name, user.last_name].filter(Boolean).join(" ") || user.username || String(user.id)).run();
    }
  }
  if (!user || user.is_bot) return;
  const raw = message.text || "";
  const match = raw.match(/^\/([\w\/]+)(?:@\w+)?(?:\s+([\s\S]*))?$/);
  if (match) {
    try { await processCommand(env, message, chat, user, match[1].toLowerCase(), match[2] || ""); }
    catch (error) { await sendText(env, chat.id, "Nova error: " + String(error.message || error).slice(0, 250)); }
    return;
  }
  if (!raw.trim()) return;
  const isPrivate = chat.type === "private";
  const botName = String(env.BOT_USERNAME || "").replace(/^@/, "").toLowerCase();
  const mentioned = botName && raw.toLowerCase().includes("@" + botName);
  const replied = message.reply_to_message?.from?.is_bot && (!botName || message.reply_to_message.from.username?.toLowerCase() === botName);
  if (!isPrivate && !mentioned && !replied) return;
  const prompt = botName ? raw.replace(new RegExp("@" + botName, "ig"), "").trim() : raw.trim();
  try {
    const answer = await askNova(env, chat.id, user.id, prompt || "Please help.");
    await sendText(env, chat.id, answer);
  } catch (error) {
    await sendText(env, chat.id, "AI error: " + String(error.message || error).slice(0, 250));
  }
}

async function teamApi(request, env, url) {
  const roles = ["owner", "admin", "channel_manager", "group_manager", "moderator"];
  const auth = await authorize(request, env, roles);
  if (auth.response) return auth.response;
  const { user, role } = auth;
  const db = env.DB;
  const path = url.pathname;
  if (path === "/team/api/telegram/webhook/setup" && request.method === "POST") {
    if (role !== "owner") return json({ ok: false, error: "Only the Owner can configure the Telegram webhook." }, 403);
    if (!env.TELEGRAM_WEBHOOK_SECRET || !/^[A-Za-z0-9_-]{1,256}$/.test(env.TELEGRAM_WEBHOOK_SECRET)) {
      return json({ ok: false, error: "TELEGRAM_WEBHOOK_SECRET is missing or invalid. Configure a 1–256 character Telegram-compatible secret in Cloudflare." }, 503);
    }
    const webhookUrl = new URL("/telegram/webhook", request.url).toString();
    const result = await telegram(env, "setWebhook", {
      url: webhookUrl,
      secret_token: env.TELEGRAM_WEBHOOK_SECRET,
      allowed_updates: ["message", "edited_message", "my_chat_member", "chat_member"],
      drop_pending_updates: false,
    });
    await audit(db, user.id, "telegram_webhook_registered", "telegram_bot", "test_bot", { webhook_url: webhookUrl });
    return json({ ok: true, webhook_url: webhookUrl, telegram_result: result });
  }
  if (path === "/team/api/telegram/webhook/info" && request.method === "GET") {
    if (role !== "owner") return json({ ok: false, error: "Only the Owner can inspect the Telegram webhook." }, 403);
    const info = await telegram(env, "getWebhookInfo", {});
    return json({ ok: true, webhook: {
      url: info.url || "", has_custom_certificate: Boolean(info.has_custom_certificate),
      pending_update_count: info.pending_update_count || 0, ip_address: info.ip_address || "",
      last_error_date: info.last_error_date || null, last_error_message: info.last_error_message || "",
      allowed_updates: info.allowed_updates || [],
    } });
  }
  if (path === "/team/api/bootstrap" && request.method === "GET") {
    const activeGroups = await db.prepare("SELECT chat_id,title,type,username,status,added_at,last_seen FROM bot_groups ORDER BY status DESC,title COLLATE NOCASE").all();
    const groups = activeGroups.results || [];
    const activeIds = groups.filter((g) => g.status === "active").map((g) => g.chat_id);
    const requested = url.searchParams.get("group_id") || "all";
    let scope = activeIds, selected = "all";
    if (requested !== "all") {
      const gid = Number(requested);
      if (!Number.isSafeInteger(gid) || !activeIds.includes(gid)) return json({ ok: false, error: "This group is not currently active for Nova." }, 404);
      scope = [gid]; selected = gid;
    }
    let members = 0, active = 0, messages = 0, mentions = 0, received = 0, recentMembers = [], recentMentions = [];
    if (scope.length) {
      const marks = scope.map(() => "?").join(",");
      const params = scope;
      members = (await db.prepare(`SELECT COUNT(DISTINCT user_id) AS n FROM members WHERE chat_id IN (${marks})`).bind(...params).first())?.n || 0;
      active = (await db.prepare(`SELECT COUNT(DISTINCT user_id) AS n FROM activity_counts WHERE chat_id IN (${marks}) AND day>=date('now','-30 days')`).bind(...params).first())?.n || 0;
      messages = (await db.prepare(`SELECT COALESCE(SUM(message_count),0) AS n FROM activity_counts WHERE chat_id IN (${marks}) AND day>=date('now','-7 days')`).bind(...params).first())?.n || 0;
      mentions = (await db.prepare(`SELECT COUNT(*) AS n FROM group_mention_activity WHERE chat_id IN (${marks}) AND day>=date('now','-7 days')`).bind(...params).first())?.n || 0;
      received = (await db.prepare(`SELECT COUNT(*) AS n FROM group_mention_activity WHERE chat_id IN (${marks}) AND target_user_id IS NOT NULL AND day>=date('now','-7 days')`).bind(...params).first())?.n || 0;
      recentMembers = (await db.prepare(`SELECT m.user_id,m.name,m.last_seen AS seen,m.chat_id,COALESCE(g.title,CAST(m.chat_id AS TEXT)) AS group_title
        FROM members m LEFT JOIN bot_groups g ON g.chat_id=m.chat_id WHERE m.chat_id IN (${marks}) ORDER BY m.last_seen DESC LIMIT 50`).bind(...params).all()).results || [];
      recentMentions = (await db.prepare(`SELECT a.actor_user_id AS sender_uid,a.actor_name AS sender_name,a.target_user_id AS target_uid,a.target_name,a.mention_type,a.created_at,a.chat_id,
        COALESCE(g.title,CAST(a.chat_id AS TEXT)) AS group_title FROM group_mention_activity a LEFT JOIN bot_groups g ON g.chat_id=a.chat_id
        WHERE a.chat_id IN (${marks}) AND a.day>=date('now','-7 days') ORDER BY a.created_at DESC LIMIT 20`).bind(...params).all()).results || [];
    }
    for (const group of groups) {
      const [mc, ac, xc] = await Promise.all([
        db.prepare("SELECT COUNT(*) AS n FROM members WHERE chat_id=?").bind(group.chat_id).first(),
        db.prepare("SELECT COALESCE(SUM(message_count),0) AS n FROM activity_counts WHERE chat_id=? AND day>=date('now','-7 days')").bind(group.chat_id).first(),
        db.prepare("SELECT COUNT(*) AS n FROM group_mention_activity WHERE chat_id=? AND day>=date('now','-7 days')").bind(group.chat_id).first(),
      ]);
      group.members_count = mc?.n || 0; group.messages_week = ac?.n || 0; group.mentions_week = xc?.n || 0;
    }
    const tasks = (await db.prepare("SELECT * FROM team_tasks ORDER BY created_at DESC LIMIT 8").all()).results || [];
    const counts = (await db.prepare("SELECT status,COUNT(*) AS n FROM team_tasks GROUP BY status").all()).results || [];
    const countMap = Object.fromEntries(counts.map((x) => [x.status, x.n]));
    const rolesRows = (await db.prepare(`SELECT r.user_id,r.role,r.created_at,
      COALESCE(MAX(m.name),CAST(r.user_id AS TEXT)) AS display_name,COALESCE(MAX(m.username),'') AS username
      FROM team_roles r LEFT JOIN members m ON m.user_id=r.user_id GROUP BY r.user_id,r.role,r.created_at ORDER BY r.created_at DESC`).all()).results || [];
    const rolesList = [{ user_id: Number(env.NOVA_OWNER_ID), display_name: "Project Owner", username: "", role: "Owner", created_at: "Protected" },
      ...await Promise.all(rolesRows.map(async (r) => {
        const profile = await db.prepare("SELECT value FROM bot_settings WHERE key=?").bind("team_role_profile:" + r.user_id).first();
        let saved = {}; try { saved = JSON.parse(profile?.value || "{}"); } catch {}
        return { ...r, display_name: saved.display_name || r.display_name, username: saved.username || r.username, role: ROLE_LABELS[r.role] || r.role };
      }))];
    const announcements = (await db.prepare("SELECT id,title,content AS body,created_by,created_at FROM team_announcements ORDER BY created_at DESC LIMIT 5").all()).results || [];
    const logs = (await db.prepare("SELECT actor_user_id AS actor_id,action,target_id AS target,details_json AS details,created_at FROM team_audit_logs ORDER BY created_at DESC LIMIT 8").all()).results || [];
    const tasksOut = tasks.map((t) => ({ ...t, status: ({ open: "Pending", in_progress: "In Progress", done: "Completed", cancelled: "Cancelled" })[t.status] || t.status }));
    return json({ ok: true, user, role: ROLE_LABELS[role] || role, groups, selected_group: selected,
      stats: { groups: activeIds.length, members, active, messages_week: messages, mentions_week: mentions, mentions_received_week: received,
        tasks_pending: countMap.open || 0, tasks_progress: countMap.in_progress || 0, tasks_done: countMap.done || 0,
        announcements: (await db.prepare("SELECT COUNT(*) AS n FROM team_announcements").first())?.n || 0 },
      members: recentMembers, mentions: recentMentions, roles: rolesList, tasks: tasksOut, announcements, logs });
  }
  if (path === "/team/api/analytics" && request.method === "GET") {
    const groups = (await db.prepare("SELECT chat_id,title FROM bot_groups WHERE status='active' ORDER BY title COLLATE NOCASE").all()).results || [];
    const allIds = groups.map((g) => g.chat_id);
    const requested = url.searchParams.get("group_id") || "all";
    let scope = allIds;
    if (requested !== "all") {
      const gid = Number(requested);
      if (!Number.isSafeInteger(gid) || !allIds.includes(gid)) return json({ ok: false, error: "This group is not currently active for Nova." }, 404);
      scope = [gid];
    }
    const days = Math.max(7, Math.min(30, Number(url.searchParams.get("days") || 7)));
    if (!scope.length) return json({ ok: true, days, daily: [], total_messages: 0, active_members_total: 0, top_members: [], groups: [] });
    const marks = scope.map(() => "?").join(",");
    const since = "-" + String(days - 1) + " days";
    const daily = (await db.prepare(`SELECT day,COALESCE(SUM(message_count),0) AS messages,COUNT(DISTINCT user_id) AS active_members
      FROM activity_counts WHERE chat_id IN (${marks}) AND day>=date('now',?) GROUP BY day ORDER BY day ASC`)
      .bind(...scope, since).all()).results || [];
    const topMembers = (await db.prepare(`SELECT a.user_id,MAX(a.name) AS name,COALESCE(MAX(m.username),'') AS username,
        COALESCE(SUM(a.message_count),0) AS messages,COUNT(DISTINCT a.day) AS active_days
      FROM activity_counts a LEFT JOIN members m ON m.chat_id=a.chat_id AND m.user_id=a.user_id
      WHERE a.chat_id IN (${marks}) AND a.day>=date('now',?)
      GROUP BY a.user_id ORDER BY messages DESC,active_days DESC LIMIT 10`).bind(...scope, since).all()).results || [];
    const totalMessages = daily.reduce((sum, row) => sum + Number(row.messages || 0), 0);
    for (const member of topMembers) member.percentage = totalMessages ? Number((Number(member.messages || 0) / totalMessages * 100).toFixed(1)) : 0;
    const activeMembers = (await db.prepare(`SELECT COUNT(DISTINCT user_id) AS n FROM activity_counts
      WHERE chat_id IN (${marks}) AND day>=date('now',?)`).bind(...scope, since).first())?.n || 0;
    const groupStats = (await db.prepare(`SELECT g.chat_id,g.title,COALESCE(SUM(a.message_count),0) AS messages,
      COUNT(DISTINCT a.user_id) AS active_members FROM bot_groups g LEFT JOIN activity_counts a
      ON a.chat_id=g.chat_id AND a.day>=date('now',?) WHERE g.chat_id IN (${marks})
      GROUP BY g.chat_id,g.title ORDER BY messages DESC,g.title COLLATE NOCASE`)
      .bind(since, ...scope).all()).results || [];
    return json({ ok: true, days, daily, total_messages: totalMessages, active_members_total: activeMembers, top_members: topMembers, groups: groupStats });
  }
  if (path === "/team/api/members" && request.method === "GET") {
    const includeHistory = url.searchParams.get("include_history") === "1";
    const groups = (await db.prepare("SELECT chat_id FROM bot_groups WHERE status='active' OR ?=1").bind(includeHistory ? 1 : 0).all()).results || [];
    const allIds = groups.map((g) => g.chat_id);
    const requested = url.searchParams.get("group_id") || "all";
    let scope = allIds;
    if (requested !== "all") { const gid = Number(requested); if (!Number.isSafeInteger(gid) || !allIds.includes(gid)) return json({ ok:false,error:"This group is not available in the selected scope." },404); scope=[gid]; }
    const limit = Math.max(1,Math.min(100,Number(url.searchParams.get("limit")||100)));
    const offset = Math.max(0,Number(url.searchParams.get("offset")||0));
    const q = clean(url.searchParams.get("q"),100);
    const status = clean(url.searchParams.get("status"),16);
    if (!scope.length) return json({ok:true,members:[],total:0,limit,offset,query:q});
    const marks=scope.map(()=>" ?".trim()).join(",");
    let where="m.chat_id IN ("+marks+")",params=[...scope];
    if(q){where+=" AND (m.name LIKE ? OR m.username LIKE ? OR CAST(m.user_id AS TEXT) LIKE ? OR COALESCE(meta.value,'') LIKE ?)";const p="%"+q+"%";params.push(p,p,p,p);}
    if(["Active","Inactive","Bot","Deleted"].includes(status)){where+=" AND COALESCE(meta.value,'') LIKE ?";params.push('%"member_status":"'+status+'"%');}
    const join=" FROM members m LEFT JOIN bot_groups g ON g.chat_id=m.chat_id LEFT JOIN bot_settings meta ON meta.key='member_meta:' || CAST(m.chat_id AS TEXT) || ':' || CAST(m.user_id AS TEXT) ";
    const total=(await db.prepare("SELECT COUNT(*) AS n"+join+"WHERE "+where).bind(...params).first())?.n||0;
    const rows=(await db.prepare("SELECT m.user_id,m.name,m.username,m.last_seen AS seen,m.chat_id,COALESCE(g.title,CAST(m.chat_id AS TEXT)) AS group_title,g.status AS group_status,meta.value AS meta_json"+join+"WHERE "+where+" ORDER BY m.name COLLATE NOCASE LIMIT ? OFFSET ?").bind(...params,limit,offset).all()).results||[];
    const membersOut=rows.map(m=>{let meta={};try{meta=JSON.parse(m.meta_json||"{}")}catch{}return {...m,nucs_id:clean(meta.nucs_id,40),member_status:["Active","Inactive","Bot","Deleted"].includes(meta.member_status)?meta.member_status:"Active",activity_pct:Number(meta.activity_pct)||0,source:meta.source||"live"};});
    return json({ok:true,members:membersOut,total,limit,offset,query:q,include_history:includeHistory});
  }
  const memberMatch = path.match(/^\/team\/api\/members\/(-?\d+)\/(\d+)$/);
  if (memberMatch && request.method === "PATCH") {
    if (!["owner","admin"].includes(role)) return json({ok:false,error:"Only the Owner or Admin can edit member records."},403);
    const chatId=Number(memberMatch[1]),targetId=Number(memberMatch[2]);
    if(!Number.isSafeInteger(chatId)||!Number.isSafeInteger(targetId)||targetId<=0) return json({ok:false,error:"Invalid member identifier."},400);
    const exists=await db.prepare("SELECT user_id FROM members WHERE chat_id=? AND user_id=?").bind(chatId,targetId).first();
    if(!exists) return json({ok:false,error:"Member record not found."},404);
    const body=await request.json().catch(()=>({}));
    const nucsId=clean(body.nucs_id,40),memberStatus=clean(body.member_status,16)||"Active";
    if(nucsId&&!/^NUCS-[A-Za-z0-9-]{4,32}$/i.test(nucsId)) return json({ok:false,error:"NUCS ID format must look like NUCS-2610962."},400);
    if(!["Active","Inactive","Bot","Deleted"].includes(memberStatus)) return json({ok:false,error:"Invalid member status."},400);
    const key="member_meta:"+chatId+":"+targetId,existing=await db.prepare("SELECT value FROM bot_settings WHERE key=?").bind(key).first();
    let meta={};try{meta=JSON.parse(existing?.value||"{}")}catch{}
    meta.nucs_id=nucsId;meta.member_status=memberStatus;meta.updated_at=now();meta.updated_by=user.id;meta.source="dashboard_edit";
    await db.prepare("INSERT INTO bot_settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at").bind(key,JSON.stringify(meta),now()).run();
    await audit(db,user.id,"member_profile_updated","member",chatId+":"+targetId,{nucs_id_changed:true,member_status:memberStatus});
    return json({ok:true,member:{chat_id:chatId,user_id:targetId,nucs_id:nucsId,member_status:memberStatus}});
  }
  const roleMatch = path.match(/^\/team\/api\/roles\/(\d+)$/);
  if (path === "/team/api/roles" && request.method === "POST") {
    if (role !== "owner") return json({ ok: false, error: "Only the Owner can manage roles." }, 403);
    const body = await request.json().catch(() => ({}));
    const target = Number(String(body.user_id || "").trim());
    const rawRole = String(body.role || "").trim().toLowerCase();
    const roleAliases = { "admin":"admin", "channel manager":"channel_manager", "channel_manager":"channel_manager", "group manager":"group_manager", "group_manager":"group_manager", "moderator":"moderator" };
    const selected = roleAliases[rawRole] || "";
    const displayName = clean(body.display_name, 120);
    const username = clean(String(body.username || "").replace(/^@/, ""), 64).replace(/[^A-Za-z0-9_]/g, "");
    if (!Number.isSafeInteger(target) || target <= 0 || !ASSIGNABLE_ROLES.has(selected)) return json({ ok: false, error: "Telegram Numeric ID မှန်ကန်စွာထည့်ပြီး Role ကိုရွေးပါ။ Username တစ်ခုတည်းဖြင့် Telegram ID ကို အစားထိုး၍မရပါ။" }, 400);
    if (target === Number(env.NOVA_OWNER_ID)) return json({ ok: false, error: "Owner role is protected and cannot be changed." }, 403);
    const stamp = now();
    await db.prepare(`INSERT INTO team_roles(user_id,role,granted_by,created_at,updated_at) VALUES(?,?,?,?,?)
      ON CONFLICT(user_id) DO UPDATE SET role=excluded.role,granted_by=excluded.granted_by,updated_at=excluded.updated_at`)
      .bind(target, selected, user.id, stamp, stamp).run();
    const profileKey = "team_role_profile:" + target;
    const existingProfile = await db.prepare("SELECT value FROM bot_settings WHERE key=?").bind(profileKey).first();
    let profile = {}; try { profile = JSON.parse(existingProfile?.value || "{}"); } catch {}
    if (displayName) profile.display_name = displayName;
    if (username) profile.username = username;
    profile.updated_at = stamp;
    await db.prepare("INSERT INTO bot_settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at")
      .bind(profileKey, JSON.stringify(profile), stamp).run();
    await audit(db, user.id, "role_granted", "user", target, { role: selected, username: username || null, display_name: displayName || null });
    return json({ ok: true });
  }
  if (roleMatch && request.method === "DELETE") {
    if (role !== "owner") return json({ ok: false, error: "Only the Owner can manage roles." }, 403);
    const target = Number(roleMatch[1]);
    if (target === Number(env.NOVA_OWNER_ID)) return json({ ok: false, error: "Owner access cannot be removed." }, 403);
    await db.prepare("DELETE FROM team_roles WHERE user_id=?").bind(target).run();
    await audit(db, user.id, "role_revoked", "user", target, {});
    return json({ ok: true });
  }
  if (path === "/team/api/tasks" && request.method === "POST") {
    if (!["owner", "admin", "group_manager"].includes(role)) return json({ ok: false, error: "You do not have permission for this action." }, 403);
    const body = await request.json().catch(() => ({}));
    const title = clean(body.title, 160), description = clean(body.description, 2000);
    if (!title) return json({ ok: false, error: "Task title is required." }, 400);
    const id = crypto.randomUUID(), stamp = now();
    await db.prepare("INSERT INTO team_tasks(id,title,description,status,created_by,created_at,updated_at) VALUES(?,?,?,'open',?,?,?)")
      .bind(id, title, description, user.id, stamp, stamp).run();
    await audit(db, user.id, "task_created", "task", id, { title });
    return json({ ok: true, id });
  }
  const taskMatch = path.match(/^\/team\/api\/tasks\/([0-9a-f-]+)$/i);
  if (taskMatch && request.method === "PATCH") {
    if (!["owner", "admin", "group_manager"].includes(role)) return json({ ok: false, error: "You do not have permission for this action." }, 403);
    const body = await request.json().catch(() => ({}));
    const map = { Pending: "open", "In Progress": "in_progress", Completed: "done", Cancelled: "cancelled" };
    const status = map[String(body.status || "")];
    if (!status) return json({ ok: false, error: "Invalid task status." }, 400);
    const id = taskMatch[1];
    await db.prepare("UPDATE team_tasks SET status=?,updated_at=? WHERE id=?").bind(status, now(), id).run();
    await audit(db, user.id, "task_updated", "task", id, { status });
    return json({ ok: true });
  }
  if (path === "/team/api/broadcast" && request.method === "POST") {
    if (!["owner", "admin"].includes(role)) return json({ ok: false, error: "Only the Owner or Admin can broadcast to all groups." }, 403);
    const body = await request.json().catch(() => ({}));
    const text = clean(body.text, 4000);
    if (!text) return json({ ok: false, error: "Broadcast message is required." }, 400);
    const results = await broadcastToActiveGroups(env, async (chatId) => (await sendText(env, chatId, text)).message_id);
    const sent = results.filter((r) => r.ok).length, failed = results.filter((r) => !r.ok);
    await audit(db, user.id, "dashboard_broadcast_sent", "telegram_groups", "all_active", { sent, failed: failed.map((r) => ({ chat_id: r.chat_id, error: r.error })) });
    return json({ ok: true, total: results.length, sent, failed: failed.length, results });
  }
  if (path === "/team/api/saved-messages" && request.method === "GET") {
    if (!["owner", "admin"].includes(role)) return json({ ok: false, error: "Only the Owner or Admin can view saved messages." }, 403);
    const limit = Math.max(1, Math.min(50, Number(url.searchParams.get("limit") || 30)));
    const offset = Math.max(0, Number(url.searchParams.get("offset") || 0));
    const q = clean(url.searchParams.get("q"), 100);
    const groupId = url.searchParams.get("group_id") || "all";
    let where = "1=1", params = [];
    if (groupId !== "all") {
      const gid = Number(groupId);
      if (!Number.isSafeInteger(gid)) return json({ ok: false, error: "Invalid group filter." }, 400);
      where += " AND chat_id=?";
      params.push(gid);
    }
    if (q) {
      where += " AND (text_content LIKE ? OR sender_name LIKE ? OR sender_username LIKE ? OR group_title LIKE ? OR content_type LIKE ?)";
      const pattern = "%" + q + "%";
      params.push(pattern, pattern, pattern, pattern, pattern);
    }
    const total = (await db.prepare("SELECT COUNT(*) AS n FROM saved_messages WHERE " + where).bind(...params).first())?.n || 0;
    const rows = (await db.prepare("SELECT id,chat_id,message_id,group_title,sender_id,sender_name,sender_username,content_type,text_content,original_date,saved_by,saved_by_name,saved_at FROM saved_messages WHERE " + where + " ORDER BY saved_at DESC LIMIT ? OFFSET ?")
      .bind(...params, limit, offset).all()).results || [];
    return json({ ok: true, messages: rows, total, limit, offset, query: q });
  }
  if (path === "/team/api/announcements" && request.method === "POST") {
    if (!["owner", "admin", "channel_manager"].includes(role)) return json({ ok: false, error: "You do not have permission for this action." }, 403);
    const body = await request.json().catch(() => ({}));
    const title = clean(body.title, 160), content = clean(body.body, 4000);
    if (!title || !content) return json({ ok: false, error: "Announcement title and message are required." }, 400);
    const id = crypto.randomUUID(), stamp = now();
    await db.prepare("INSERT INTO team_announcements(id,title,content,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?)")
      .bind(id, title, content, user.id, stamp, stamp).run();
    await audit(db, user.id, "announcement_created", "announcement", id, { title });
    return json({ ok: true, id });
  }
  return json({ ok: false, error: "Not found." }, 404);
}


async function verifyScanRequest(request, env, rawBody) {
  const secret = String(env.NOVA_SCAN_SECRET || "");
  const timestamp = request.headers.get("X-Nova-Scan-Timestamp") || "";
  const signature = (request.headers.get("X-Nova-Scan-Signature") || "").toLowerCase();
  if (secret.length < 32 || !/^\d{10}$/.test(timestamp) || !/^[a-f0-9]{64}$/.test(signature)) return false;
  const age = Math.abs(Math.floor(Date.now() / 1000) - Number(timestamp));
  if (age > 300) return false;
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const digest = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(timestamp + "." + rawBody)));
  const expected = hex(digest);
  return safeEqual(expected, signature);
}

async function listBotScanGroups(request, env) {
  const rawBody = await request.text();
  if (rawBody.length > 2000) return json({ ok: false, error: "Request is too large." }, 413);
  if (!(await verifyScanRequest(request, env, rawBody))) return json({ ok: false, error: "Unauthorized scan request." }, 401);
  try { JSON.parse(rawBody || "{}"); } catch { return json({ ok: false, error: "Invalid JSON body." }, 400); }
  const result = await env.DB.prepare(`SELECT chat_id,title,type,username,last_seen
    FROM bot_groups WHERE status='active' ORDER BY title COLLATE NOCASE`).all();
  return json({ ok: true, groups: result.results || [] });
}

async function listPendingMtprotoScans(request, env) {
  const rawBody = await request.text();
  if (rawBody.length > 2000) return json({ ok: false, error: "Request is too large." }, 413);
  if (!(await verifyScanRequest(request, env, rawBody))) return json({ ok: false, error: "Unauthorized scan request." }, 401);
  try { JSON.parse(rawBody || "{}"); } catch { return json({ ok: false, error: "Invalid JSON body." }, 400); }
  const rows = (await env.DB.prepare(`SELECT q.key,q.value,g.chat_id,g.title,g.type,g.username
    FROM bot_settings q JOIN bot_groups g
      ON q.key='mtproto_scan:' || CAST(g.chat_id AS TEXT)
    WHERE q.key LIKE 'mtproto_scan:%' AND g.status='active'
    ORDER BY q.updated_at ASC LIMIT 20`).all()).results || [];
  const groups = [];
  for (const row of rows) {
    let state;
    try { state = JSON.parse(row.value || "{}"); } catch { continue; }
    if (state.status !== "pending") continue;
    const retryAt = Date.parse(state.next_attempt_at || "");
    if (Number.isFinite(retryAt) && retryAt > Date.now()) continue;
    groups.push({
      chat_id: Number(row.chat_id),
      title: row.title || "",
      type: row.type || "supergroup",
      username: row.username || "",
    });
  }
  return json({ ok: true, groups: groups.slice(0, 1) });
}

async function recordMtprotoScanResult(request, env) {
  const rawBody = await request.text();
  if (rawBody.length > 4000) return json({ ok: false, error: "Request is too large." }, 413);
  if (!(await verifyScanRequest(request, env, rawBody))) return json({ ok: false, error: "Unauthorized scan request." }, 401);
  let payload;
  try { payload = JSON.parse(rawBody); } catch { return json({ ok: false, error: "Invalid JSON body." }, 400); }
  const chatId = Number(payload.group_id);
  if (!Number.isSafeInteger(chatId) || chatId >= 0 || typeof payload.success !== "boolean") {
    return json({ ok: false, error: "Invalid scan result." }, 400);
  }
  const key = "mtproto_scan:" + String(chatId);
  const row = await env.DB.prepare("SELECT value FROM bot_settings WHERE key=?").bind(key).first();
  if (!row) return json({ ok: false, error: "No queued scan exists for this group." }, 404);
  if (payload.success) {
    await env.DB.prepare("DELETE FROM bot_settings WHERE key=?").bind(key).run();
    return json({ ok: true, completed: true, group_id: chatId });
  }
  let previous = {};
  try { previous = JSON.parse(row.value || "{}"); } catch {}
  const attempts = Math.max(0, Number(previous.attempts) || 0) + 1;
  const backoffHours = [1, 6, 24][Math.min(attempts - 1, 2)];
  const nextAttempt = new Date(Date.now() + backoffHours * 60 * 60 * 1000).toISOString();
  const stamp = now();
  const state = JSON.stringify({
    status: "pending",
    attempts,
    requested_at: previous.requested_at || stamp,
    next_attempt_at: nextAttempt,
    last_error: clean(payload.error, 500),
  });
  await env.DB.prepare("UPDATE bot_settings SET value=?,updated_at=? WHERE key=?")
    .bind(state, stamp, key).run();
  return json({ ok: true, completed: false, group_id: chatId, attempts, retry_after: nextAttempt });
}

async function receiveMtprotoScan(request, env) {
  const rawBody = await request.text();
  if (rawBody.length > 900000) return json({ ok: false, error: "Scan batch is too large." }, 413);
  if (!(await verifyScanRequest(request, env, rawBody))) return json({ ok: false, error: "Unauthorized scan request." }, 401);
  let payload;
  try { payload = JSON.parse(rawBody); } catch { return json({ ok: false, error: "Invalid JSON body." }, 400); }
  const group = payload.group || {};
  const chatId = Number(group.chat_id);
  const users = payload.members;
  if (!Number.isSafeInteger(chatId) || chatId >= 0 || !Array.isArray(users) || users.length < 1 || users.length > 100) {
    return json({ ok: false, error: "Invalid group or member batch." }, 400);
  }
  const title = clean(group.title, 255);
  const type = ["group", "supergroup"].includes(group.type) ? group.type : "supergroup";
  const username = clean(group.username, 64).replace(/^@/, "");
  const stamp = now();
  const statements = [env.DB.prepare(`INSERT INTO bot_groups(chat_id,title,type,username,status,added_at,last_seen)
    VALUES(?,?,?,?, 'active',?,?)
    ON CONFLICT(chat_id) DO UPDATE SET
      title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE bot_groups.title END,
      type=excluded.type,
      username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE bot_groups.username END,
      status='active',last_seen=excluded.last_seen`)
    .bind(chatId, title, type, username, stamp, stamp)];
  let accepted = 0;
  for (const item of users) {
    const userId = Number(item?.user_id);
    if (!Number.isSafeInteger(userId) || userId <= 0 || item?.is_bot || item?.deleted) continue;
    const first = clean(item.first_name, 128), last = clean(item.last_name, 128);
    const userName = clean(item.username, 64).replace(/^@/, "");
    const name = clean(item.name, 256) || [first, last].filter(Boolean).join(" ") || userName || String(userId);
    statements.push(env.DB.prepare(`INSERT INTO members(chat_id,user_id,name,username,first_name,last_name,is_bot,source,first_seen,last_seen)
      VALUES(?,?,?,?,?,?,0,'telethon',?,?)
      ON CONFLICT(chat_id,user_id) DO UPDATE SET
        name=excluded.name,username=excluded.username,first_name=excluded.first_name,
        last_name=excluded.last_name,is_bot=0,source='telethon',last_seen=excluded.last_seen`)
      .bind(chatId, userId, name, userName, first, last, stamp, stamp));
    accepted++;
  }
  if (accepted) await env.DB.batch(statements);
  else await statements[0].run();
  return json({ ok: true, group_id: chatId, accepted, scan_id: clean(payload.scan_id, 80) });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") return json({ ok: true, service: "Nova Cloudflare Worker" });
    if (request.method === "GET" && url.pathname === "/team") {
      return env.ASSETS.fetch(new Request(new URL("/team_dashboard.html", request.url), request));
    }
    if (url.pathname.startsWith("/team/api/")) {
      try { return await teamApi(request, env, url); }
      catch (error) { return json({ ok: false, error: "Team API request failed." }, 500); }
    }
    if (request.method === "POST" && url.pathname === "/telegram/webhook") {
      if (!env.TELEGRAM_WEBHOOK_SECRET || request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.TELEGRAM_WEBHOOK_SECRET) {
        return json({ ok: false, error: "Unauthorized webhook." }, 401);
      }
      try {
        const update = await request.json();
        await handleUpdate(env, update);
        return json({ ok: true });
      } catch {
        return json({ ok: false, error: "Webhook processing failed." }, 500);
      }
    }
    if (request.method === "POST" && url.pathname === "/bridge/mtproto-scan/groups") {
      try { return await listBotScanGroups(request, env); }
      catch { return json({ ok: false, error: "Bot group list could not be loaded." }, 500); }
    }
    if (request.method === "POST" && url.pathname === "/bridge/mtproto-scan/pending") {
      try { return await listPendingMtprotoScans(request, env); }
      catch { return json({ ok: false, error: "Pending MTProto scans could not be loaded." }, 500); }
    }
    if (request.method === "POST" && url.pathname === "/bridge/mtproto-scan/result") {
      try { return await recordMtprotoScanResult(request, env); }
      catch { return json({ ok: false, error: "MTProto scan result could not be saved." }, 500); }
    }
    if (request.method === "POST" && url.pathname === "/bridge/mtproto-scan") {
      try { return await receiveMtprotoScan(request, env); }
      catch { return json({ ok: false, error: "MTProto scan batch could not be saved." }, 500); }
    }
    if (url.pathname === "/bridge/health") return json({ ok: true, service: "Nova Bridge" });
    return json({ ok: false, error: "Not found." }, 404);
  },
};

export { verifyInitData, saveObservedMember, recordMentions, teamApi, handleUpdate, askNova };
