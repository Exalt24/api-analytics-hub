// The browser SDK for the hub's first party event collector (POST /api/events, app/api/events.py).
//
// What it promises, each one checked in hub-events.test.ts:
//   - Nothing is stored and nothing is sent before consent. Events tracked while consent is pending are held in memory (50 at most), sent on grant and dropped on deny.
//   - A visitor is a random id kept after consent, never a fingerprint. The page path is sent without its query string or fragment.
//   - Campaign values (utm_source, utm_medium, utm_campaign and the ad click ids gclid, fbclid, ttclid, msclkid) are read from the landing URL once and carried on later events of the visit.
//   - Events are queued in storage, so a closed tab does not lose them, and sent in batches of 50 at most (fewer when they are long) as text/plain JSON (a simple cross origin request: no preflight, and sendBeacon can send it).
//   - A beacon sent as the page hides removes nothing: the browser says it took one even offline. The next send repeats the ids and the server stores each once.
//   - A lost answer is retried with backoff and jitter; the event id makes the retry safe because the server stores each id once. A 4xx other than 429 is a "never": the batch is dropped.
//   - A property whose key looks like personal data is dropped before it is queued, and the same rule runs again on the server.
//   - The library never throws into the host page: a bad call returns false.
//
// Only syntax that Node can strip (no enums, no parameter properties), so the same file is the test subject and, through build.mjs, the browser file.

                                                                                                                                            
                                                       
                                                                                                                                               
                       
                   
                   
                        
                               
                                                                                                                                                                 
                                                      
                     
                                        
                        
                                                     
                                                                    
                    
                    
                   
                           
                    
  
                           
                   
               
                       
                   
             
                     
                
                       
                    
                                                           
  

const NAME_RE = /^[a-z][a-z0-9_]{0,63}$/;
const PROP_KEY_RE = /^[A-Za-z][A-Za-z0-9_]{0,39}$/;
const PII_WORDS = ["email", "phone", "password", "passwd", "passcode", "card", "cvv", "ssn", "iban", "address", "firstname", "lastname", "fullname", "birthdate", "dob", "token", "secret"];
const CLICK_IDS = ["gclid", "fbclid", "ttclid", "msclkid"];
const BATCH = 50;
// under the hub's 64 KB, which is also all a browser lets keepalive requests carry at once, with room left for the page's own
const BATCH_BYTES = 48_000;
const HELD_MAX = 50;
const K_ANON = "he_aid";
const K_USER = "he_uid";
const K_QUEUE = "he_q";
const K_TOUCH = "he_touch";

export function looksPersonal(key        )          {
  const flat = key.toLowerCase().replace(/[^a-z0-9]/g, "");
  return PII_WORDS.some((w) => flat.includes(w));
}

function memoryStorage()              {
  const m = new Map                ();
  return { getItem: (k) => (m.has(k) ? (m.get(k)          ) : null), setItem: (k, v) => void m.set(k, v), removeItem: (k) => void m.delete(k) };
}

// a full or blocked store throws, and that must not reach the shop's page: what it will not hold stays in memory
function safeStorage(real             )              {
  const spare = memoryStorage();
  const tried =    (f         )           => {
    try {
      return f();
    } catch {
      return null;
    }
  };
  return {
    getItem: (k) => spare.getItem(k) ?? tried(() => real.getItem(k)),
    setItem: (k, v) => {
      spare.setItem(k, v);
      tried(() => (real.setItem(k, v), spare.removeItem(k)));
    },
    removeItem: (k) => (spare.removeItem(k), void tried(() => real.removeItem(k))),
  };
}

function defaultHex(bytes        )         {
  const a = new Uint8Array(bytes);
  globalThis.crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, "0")).join("");
}

// whole characters only: half an emoji (a text cut through one) or a NUL cannot be saved by the hub
function whole(v        , n        )         {
  return v.slice(0, n).replace(/[\0\p{Surrogate}]/gu, "");
}

function clip(v                           , n        )                     {
  if (!v) return undefined;
  const t = v.trim();
  return t ? whole(t, n) : undefined;
}

export function readTouch(search        , referrer        , ownHost        )        {
  const q = new URLSearchParams(search);
  const touch        = {};
  const source = clip(q.get("utm_source"), 100);
  const medium = clip(q.get("utm_medium"), 100);
  const campaign = clip(q.get("utm_campaign"), 200);
  if (source) touch.source = source;
  if (medium) touch.medium = medium;
  if (campaign) touch.campaign = campaign;
  for (const kind of CLICK_IDS) {
    const id = clip(q.get(kind), 200);
    if (id) {
      touch.click_id_kind = kind;
      touch.click_id = id;
      break;
    }
  }
  if (!Object.keys(touch).length && referrer) {
    try {
      const host = new URL(referrer).hostname;
      if (host && host !== ownHost) touch.referrer_host = whole(host, 253);
    } catch {
      // a referrer that is not a URL is no touch
    }
  }
  return touch;
}

export function createClient(options         ) {
  const local = safeStorage(options.storage ?? memoryStorage());
  const session = safeStorage(options.sessionStorage ?? memoryStorage());
  const now = options.now ?? (() => Date.now());
  const hex = options.randomHex ?? defaultHex;
  const rand01 = options.rand01 ?? Math.random;
  const schedule = options.schedule ?? ((fn            , ms        ) => setTimeout(fn, ms));
  const flushAt = options.flushAt ?? 10;
  const flushIntervalMs = options.flushIntervalMs ?? 5000;
  const maxQueue = options.maxQueue ?? 1000;
  let consent          = options.consent ?? "pending";
  let held                                                                                                                                                = [];
  let touchInMemory                   ;
  let queue                = [];
  let current                       = null;
  let failures = 0;
  let timerSet = false;
  let timerToken = 0;
  let lastTs = 0;
  let dropped = 0;

  function loadQueue()       {
    try {
      const raw = local.getItem(K_QUEUE);
      const held = raw ? (JSON.parse(raw)           ) : [];
      queue = Array.isArray(held) ? (held                 ) : [];
    } catch {
      queue = [];
    }
  }
  function saveQueue()       {
    try {
      if (queue.length > maxQueue) queue = queue.slice(queue.length - maxQueue);
      local.setItem(K_QUEUE, JSON.stringify(queue));
    } catch {
      // a full or blocked store: the in memory queue still works for this page
    }
  }
  if (consent === "granted") loadQueue();

  function anonymousId()         {
    let id = local.getItem(K_ANON);
    if (!id) {
      id = "a" + hex(10);
      local.setItem(K_ANON, id);
    }
    return id;
  }

  function currentTouch()        {
    const loc = options.location;
    const fromUrl = loc ? readTouch(loc.search, options.referrer ?? "", loc.hostname) : {};
    const fresh = Object.keys(fromUrl).length > 0;
    let stored                    = touchInMemory;
    if (consent === "granted") {
      try {
        const raw = session.getItem(K_TOUCH);
        if (raw) stored = JSON.parse(raw)         ;
      } catch {
        stored = undefined;
      }
    }
    // a touch with campaign values replaces the stored one; a bare referrer only fills an empty store
    const storedEmpty = !stored || Object.keys(stored).length === 0;
    const next = fresh && (fromUrl.referrer_host === undefined || storedEmpty) ? fromUrl : stored ?? {};
    touchInMemory = next;
    if (consent === "granted") session.setItem(K_TOUCH, JSON.stringify(next));
    return next;
  }

  function cleanProps(props         )                                           {
    if (props === undefined || props === null) return undefined;
    if (typeof props !== "object" || Array.isArray(props)) return false;
    const out                                                   = {};
    for (const [k, v] of Object.entries(props                           )) {
      if (!PROP_KEY_RE.test(k) || looksPersonal(k) || Object.keys(out).length >= 20) {
        dropped++;
        continue;
      }
      if (v === null || typeof v === "boolean" || (typeof v === "number" && Number.isFinite(v))) out[k] = v;
      else if (typeof v === "string") out[k] = whole(v, 200);
      else dropped++;
    }
    return Object.keys(out).length ? out : undefined;
  }

  function build(h                       )              {
    const e              = { event_id: hex(16), name: h.name, anonymous_id: anonymousId(), ts: h.ts };
    const uid = local.getItem(K_USER);
    if (uid) e.user_id = uid;
    if (h.page_path) e.page_path = h.page_path;
    if (h.touch && Object.keys(h.touch).length) e.touch = h.touch;
    if (h.value_minor !== undefined) {
      e.value_minor = h.value_minor;
      e.currency = h.currency;
    }
    if (h.props) e.props = h.props;
    return e;
  }

  // Every tab of the site shares the stored queue, so it is read again before each change: a copy loaded earlier would be written over another tab's
  // events. An id sent twice is kept once by the hub.
  function enqueue(h                       )       {
    loadQueue();
    queue.push(build(h));
    saveQueue();
    if (queue.length >= flushAt) void flush();
    else if (!timerSet) arm(flushIntervalMs);
  }

  // The latest timer wins: a failed send arms the backoff even when the ordinary flush timer is already waiting, and the older timer then does nothing when it fires.
  function arm(ms        )       {
    const mine = ++timerToken;
    timerSet = true;
    schedule(() => {
      if (mine !== timerToken) return;
      timerSet = false;
      void flush();
    }, ms);
  }

  function track(name        , props          , money                                           )          {
    try {
      if (consent === "denied" || typeof name !== "string" || !NAME_RE.test(name)) return false;
      const clean = cleanProps(props);
      if (clean === false) return false;
      // strictly increasing per client: two calls in the same millisecond must still sort in the order they were made, or a funnel would read them backwards
      lastTs = Math.max(now(), lastTs + 1);
      const h                        = { name, ts: new Date(lastTs).toISOString(), touch: currentTouch() };
      const path = options.location?.pathname;
      if (path) h.page_path = whole(path.split("?")[0].split("#")[0], 512);
      if (clean) h.props = clean;
      if (money) {
        if (!Number.isInteger(money.valueMinor) || money.valueMinor < 0 || !/^[A-Z]{3}$/.test(money.currency)) return false;
        h.value_minor = money.valueMinor;
        h.currency = money.currency;
      }
      if (consent === "pending") {
        if (held.length >= HELD_MAX) held.shift();
        held.push(h);
      } else enqueue(h);
      return true;
    } catch {
      return false;
    }
  }

  function setConsent(next                      )       {
    if (next === consent) return;
    consent = next;
    if (next === "denied") {
      held = [];
      queue = [];
      touchInMemory = undefined;
      for (const k of [K_ANON, K_USER, K_QUEUE]) local.removeItem(k);
      session.removeItem(K_TOUCH);
      return;
    }
    loadQueue();
    const pending = held;
    held = [];
    for (const h of pending) queue.push(build(h));
    saveQueue();
    if (queue.length) void flush();
  }

  function identify(userId        )          {
    if (consent !== "granted" || typeof userId !== "string" || !userId.trim() || userId.length > 128) return false;
    local.setItem(K_USER, whole(userId.trim(), 128));
    return track("identify");
  }

  function send(url        , body        )                                           {
    const f = options.fetch ?? (globalThis.fetch                                            );
    return f(url, { method: "POST", headers: { "content-type": "text/plain" }, body, keepalive: true });
  }

  function payload(batch               )         {
    return JSON.stringify({ write_key: options.writeKey, sent_at: new Date(now()).toISOString(), batch });
  }

  /** The next batch: 50 at most, and fewer when they are long. */
  function next(from = 0)                {
    let bytes = 0;
    let n = 0;
    while (from + n < queue.length && n < BATCH) {
      bytes += new TextEncoder().encode(JSON.stringify(queue[from + n])).length + 1;
      if (n && bytes > BATCH_BYTES) break;
      n++;
    }
    return queue.slice(from, from + n);
  }

  // by id and not by count: while a send was out, the front of the queue may have left another way (the page was hidden, the cap trimmed it)
  function done(batch               )       {
    const gone = new Set(batch.map((e) => e.event_id));
    loadQueue();
    queue = queue.filter((e) => !gone.has(e.event_id));
  }

  // One send loop at a time. A call made while one is running waits for it and then sends what was queued meanwhile, so `await flush()` means "everything queued so far has been answered".
  // After a failure it does not start another at once: the backoff timer owns the retry.
  function flush()                {
    if (consent !== "granted") return Promise.resolve();
    if (current) return current.then(() => (queue.length && failures === 0 ? flush() : undefined));
    loadQueue();
    if (!queue.length) return Promise.resolve();
    current = run().finally(() => {
      current = null;
    });
    return current;
  }

  async function run()                {
    while (queue.length) {
      const batch = next();
      let status = 0;
      try {
        status = (await send(options.endpoint, payload(batch))).status;
      } catch {
        status = 0;
      }
      if ((status >= 200 && status < 300) || (status >= 400 && status < 500 && status !== 429)) {
        if (status >= 400) dropped += batch.length;
        done(batch);
        saveQueue();
        failures = 0;
        continue;
      }
      failures++;
      arm(Math.round(Math.min(60000, 1000 * 2 ** failures) * (0.5 + rand01())));
      return;
    }
  }

  // for pagehide: a beacon the browser takes is only queued, and offline it never arrives. Nothing is removed here: the next flush sends the same
  // ids again and the hub keeps one copy of each
  function flushOnHide()       {
    if (consent !== "granted" || !options.sendBeacon) return;
    loadQueue();
    for (let from = 0; from < queue.length; ) {
      const batch = next(from);
      if (!options.sendBeacon(options.endpoint, payload(batch))) break;
      from += batch.length;
    }
    saveQueue();
  }

  const id = ()                => (consent === "granted" ? anonymousId() : null);
  return { id, track, page: () => track("page_view"), identify, setConsent, flush, flushOnHide, queueSize: () => queue.length, heldSize: () => held.length, droppedCount: () => dropped };
}

                                                     

// The one call a site makes: wires the real browser objects and the two events that mean the page is going away.
export function init(options         , win      = globalThis)         {
  // with site data blocked, reading the property itself throws
  const read = (store                   )                          => {
    try {
      return store();
    } catch {
      return undefined;
    }
  };
  const client = createClient({
    storage: read(() => win.localStorage),
    sessionStorage: read(() => win.sessionStorage),
    location: win.location,
    referrer: win.document?.referrer,
    sendBeacon: win.navigator?.sendBeacon ? (u        , d        ) => win.navigator.sendBeacon(u, d) : undefined,
    ...options,
  });
  win.addEventListener?.("pagehide", () => client.flushOnHide());
  win.document?.addEventListener?.("visibilitychange", () => {
    if (win.document.visibilityState === "hidden") client.flushOnHide();
    else void client.flush();
  });
  return client;
}
