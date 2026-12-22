// Gimbo Bench · Eingang für geteilte Ergebnisse (Cloudflare Worker)
//
// Die App schickt ein Ergebnis mit einem Klick hierher, ohne Anmeldung. Der Worker prüft nur grob (Größe, Format,
// Kennung, wie oft von dieser Adresse) und legt es in die Warteschlange (KV). Die GitHub-Action im Repo
// Gimbo-Bench-Results holt die Warteschlange ab, rechnet jedes Ergebnis genau nach, nimmt es auf und quittiert.
// Der Worker selbst kann nichts auf GitHub schreiben: er braucht dafür keinen Schlüssel.
//
//   POST /teilen      {"data":"GB1.…","owner":"<sha256 hex>"}        → 202
//   POST /entfernen   {"id":"<guid>","key":"<geheimer Schlüssel>"}    → 202
//   GET  /eingang     (nur Action, Authorization: Bearer INBOX_KEY)   → {"items":[…]}
//   POST /erledigt    (nur Action) {"keys":["q:…","r:…"]}             → {"deleted":n}
//
// Bindungen: INBOX (KV), RATE (Rate Limiting), Geheimnis INBOX_KEY; optional GH_TOKEN zum sofortigen Anstoßen der Action.

const MAX_BODY = 64 * 1024;
const MAX_PER_DAY = 20; // geteilte Ergebnisse je Adresse und Tag
// angenommene Ergebnisse für alle zusammen: hält KV unter dem Tageskontingent für Schreibvorgänge
// shortcut: viele Adressen können das Kontingent trotzdem mit Müll aufbrauchen, bei echtem Andrang den bezahlten Tarif nehmen
const MAX_ALL_SHARES = 120;
const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const HEX64 = /^[0-9a-f]{64}$/;
const BLOB = /^GB1\.[A-Za-z0-9_-]{20,}$/;
const REPO = 'Hiarni/Gimbo-Bench-Results';

export default {
	async fetch(request, env, ctx) {
		const url = new URL(request.url);
		try {
			if (request.method === 'POST' && url.pathname === '/teilen') return await share(request, env, ctx);
			if (request.method === 'POST' && url.pathname === '/entfernen') return await remove(request, env, ctx);
			if (request.method === 'GET' && url.pathname === '/eingang') return await inbox(request, env);
			if (request.method === 'POST' && url.pathname === '/erledigt') return await done(request, env);
			if (request.method === 'GET' && url.pathname === '/') return json({ ok: true, name: 'Gimbo Bench' });
			return json({ error: 'not found' }, 404);
		} catch (e) {
			if (e instanceof Refused) return json({ error: e.code }, e.status);
			return json({ error: 'server' }, 500);
		}
	},
};

class Refused extends Error {
	constructor(code, status = 400) {
		super(code);
		this.code = code;
		this.status = status;
	}
}

function json(body, status = 200) {
	return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json; charset=utf-8' } });
}

async function readJson(request) {
	// nur echtes JSON: ein Formular oder „text/plain“ dürfte jede fremde Webseite unbemerkt aus dem Browser ihrer Besucher senden
	if (!(request.headers.get('content-type') || '').toLowerCase().startsWith('application/json')) throw new Refused('bad_request', 415);
	const len = Number(request.headers.get('content-length') || 0);
	if (len > MAX_BODY) throw new Refused('too_large', 413);
	const text = await request.text();
	if (text.length > MAX_BODY) throw new Refused('too_large', 413);
	try {
		return JSON.parse(text);
	} catch {
		throw new Refused('bad_json');
	}
}

async function sha256(text) {
	const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
	return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

/** Die ersten 64 (bzw. mit blocks = 3: 48) Bit einer IPv6-Adresse, ausgeschrieben („2001:db8::1“ → „2001:db8:0:0“). */
function prefix64(ip, blocks = 4) {
	const [head, tail] = ip.split('::');
	const h = head ? head.split(':') : [];
	const t = tail !== undefined && tail ? tail.split(':') : [];
	const full = tail === undefined ? h : [...h, ...Array(Math.max(0, 8 - h.length - t.length)).fill('0'), ...t];
	return full.slice(0, blocks).map((b) => (parseInt(b, 16) || 0).toString(16)).join(':');
}

/** Begrenzung je Adresse: kurz (Rate Limiting, ohne Speicher) und pro Tag (Zähler in KV, läuft nach 2 Tagen ab). */
async function limit(request, env, kind) {
	const ip = request.headers.get('cf-connecting-ip') || 'unknown';
	// IPv6: ein Anschluss bekommt ein ganzes /64, also nur die ersten vier Blöcke zählen (vorher „::“ ausschreiben)
	const net = ip.includes(':') ? prefix64(ip) : ip;
	const who = (await sha256(net + '|' + secret(env))).slice(0, 24); // Adresse nie im Klartext speichern
	if (env.RATE) {
		const { success } = await env.RATE.limit({ key: who });
		if (!success) throw new Refused('slow_down', 429);
		// wer ein ganzes /48 hat, hat 65 536 /64: dafür zusätzlich je /48 bremsen
		if (ip.includes(':') && !(await env.RATE.limit({ key: '48:' + (await sha256(prefix64(ip, 3) + '|' + secret(env))).slice(0, 24) })).success)
			throw new Refused('slow_down', 429);
	}
	const day = new Date().toISOString().slice(0, 10);
	if (kind === 's' && Number((await env.INBOX.get(`d:${day}:s:all`)) || 0) >= MAX_ALL_SHARES) throw new Refused('busy', 503);
	const key = `d:${day}:${kind}:${who}`;
	// shortcut: KV zählt nicht atomar, gleichzeitige Anfragen können den Tageszähler überholen; Schnellbremse ist env.RATE
	const n = Number((await env.INBOX.get(key)) || 0);
	if (n >= MAX_PER_DAY) throw new Refused('daily_limit', 429);
	return () => bump(env, key, n);
}

/** Zähler erhöhen, ohne Folgen bei einem Fehler: KV schreibt jeden Schlüssel höchstens einmal je Sekunde. */
async function bump(env, key, n) {
	try {
		await env.INBOX.put(key, String((n ?? Number((await env.INBOX.get(key)) || 0)) + 1), { expirationTtl: 2 * 86400 });
	} catch {
		// lieber einmal zu wenig gezählt als ein Ergebnis verloren
	}
}

/** „GB1.“ + Base64url(gzip(JSON)) entpacken und die Eckdaten prüfen; die genaue Prüfung macht die Action. */
async function peek(data) {
	if (typeof data !== 'string' || !BLOB.test(data)) throw new Refused('bad_data');
	let b64 = data.slice(4).replace(/-/g, '+').replace(/_/g, '/');
	b64 += '='.repeat((4 - (b64.length % 4)) % 4);
	let run;
	try {
		const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
		const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
		const text = await new Response(stream).text();
		if (text.length > 2_000_000) throw new Error('too large');
		run = JSON.parse(text);
	} catch {
		throw new Refused('bad_data');
	}
	if (!run || typeof run !== 'object' || !GUID.test(String(run.Id)) || !Number.isInteger(run.TestVersion) || !Array.isArray(run.Tests) || run.Tests.length === 0)
		throw new Refused('bad_data');
	return run;
}

async function share(request, env, ctx) {
	const body = await readJson(request);
	const owner = String(body.owner || '').toLowerCase();
	if (!HEX64.test(owner)) throw new Refused('bad_owner');
	// erst begrenzen und zählen, dann entpacken: das Entpacken ist der teure Teil, auch kaputte Daten zählen zum Tageslimit
	const count = await limit(request, env, 's');
	await count();
	const run = await peek(body.data);
	const id = String(run.Id).toLowerCase();
	await env.INBOX.put(`q:${Date.now()}:${id}`, JSON.stringify({ data: body.data, owner, at: new Date().toISOString() }), { expirationTtl: 14 * 86400 });
	// erst nach dem Speichern zählen: Müll und abgelehnte Anfragen verbrauchen die Grenze für alle nicht
	ctx.waitUntil(bump(env, `d:${new Date().toISOString().slice(0, 10)}:s:all`));
	ctx.waitUntil(nudge(env));
	return json({ ok: true, id }, 202);
}

async function remove(request, env, ctx) {
	const body = await readJson(request);
	const id = String(body.id || '').toLowerCase();
	const key = String(body.key || '');
	if (!GUID.test(id) || key.length < 32 || key.length > 200) throw new Refused('bad_request');
	const count = await limit(request, env, 'r');
	// nur den Hash speichern, den die Action mit dem Besitzer vergleicht, nie den Schlüssel der App selbst
	const proof = await sha256(`${key}:${id}`);
	await env.INBOX.put(`r:${Date.now()}:${id}`, JSON.stringify({ id, proof, at: new Date().toISOString() }), { expirationTtl: 14 * 86400 });
	await count();
	ctx.waitUntil(nudge(env));
	return json({ ok: true, id }, 202);
}

/** Gemeinsamer Schlüssel mit der Action (ohne Zeilenende, falls er beim Setzen mitkam). */
function secret(env) {
	return String(env.INBOX_KEY || '').trim();
}

function authorized(request, env) {
	const got = request.headers.get('authorization') || '';
	return secret(env).length >= 32 && got === `Bearer ${secret(env)}`;
}

async function inbox(request, env) {
	if (!authorized(request, env)) throw new Refused('unauthorized', 401);
	const items = [];
	// je Art höchstens 200: eine Flut von Lösch-Aufträgen verdrängt so keine geteilten Ergebnisse
	for (const prefix of ['q:', 'r:']) {
		let cursor, got = 0;
		do {
			const page = await env.INBOX.list({ prefix, cursor, limit: 1000 });
			for (const k of page.keys) {
				const value = await env.INBOX.get(k.name);
				if (value) items.push({ ...JSON.parse(value), key: k.name }), got++;
				if (got >= 200) break;
			}
			cursor = page.list_complete || got >= 200 ? undefined : page.cursor;
		} while (cursor);
	}
	return json({ items });
}

async function done(request, env) {
	if (!authorized(request, env)) throw new Refused('unauthorized', 401);
	const body = await readJson(request);
	const keys = Array.isArray(body.keys) ? body.keys.filter((k) => typeof k === 'string' && /^[qr]:/.test(k)).slice(0, 500) : [];
	await Promise.all(keys.map((k) => env.INBOX.delete(k)));
	return json({ deleted: keys.length });
}

/** Optional: die Action sofort anstoßen statt auf ihren Zeitplan zu warten (nur mit GH_TOKEN; ohne passiert nichts). */
async function nudge(env) {
	if (!env.GH_TOKEN) return;
	try {
		const res = await fetch(`https://api.github.com/repos/${REPO}/dispatches`, {
			method: 'POST',
			headers: {
				authorization: `Bearer ${env.GH_TOKEN}`,
				accept: 'application/vnd.github+json',
				'user-agent': 'gimbo-bench-worker',
				'content-type': 'application/json',
			},
			body: JSON.stringify({ event_type: 'eingang' }),
		});
		// 401/403: GH_TOKEN abgelaufen oder widerrufen; bis zu einem neuen dauert die Aufnahme Stunden (nur noch der Zeitplan)
		if (!res.ok) console.error(`Anstoß abgelehnt: HTTP ${res.status}`);
	} catch (e) {
		console.error(`Anstoß gescheitert: ${e}`); // der Zeitplan holt es ab
	}
}
