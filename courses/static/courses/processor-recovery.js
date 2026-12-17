// Per-attempt write-ahead copies. Neither the recovery secret nor cookies, prompts,
// hints, answers from the grader or feedback are persisted. Use HTTPS or localhost.
const ProcessorRecovery = (() => {
  "use strict";
  const prefix = "tapsyrma:processor:v1:";
  const lifetime = 24 * 60 * 60 * 1000;
  const bytes = text => new TextEncoder().encode(text);
  const digest = text => crypto.subtle.digest("SHA-256", bytes(text));
  const encode = buffer => {
    const data = new Uint8Array(buffer);
    let text = "";
    for (let i = 0; i < data.length; i += 8192) text += String.fromCharCode(...data.subarray(i, i + 8192));
    return btoa(text);
  };
  const decode = text => Uint8Array.from(atob(text), c => c.charCodeAt(0));

  function id() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16));
    b[6] = (b[6] & 15) | 64;
    b[8] = (b[8] & 63) | 128;
    return Array.from(b, (n, i) => ([4, 6, 8, 10].includes(i) ? "-" : "") + n.toString(16).padStart(2, "0")).join("");
  }

  function slots(scope) {
    return Object.keys(localStorage).filter(name => name.startsWith(scope));
  }

  // Expire records even on a shared device where the original student never returns.
  try {
    for (const name of slots(prefix)) {
      const stored = localStorage.getItem(name);
      const expires = Number(stored?.split(".", 1)[0]);
      if (!(expires > Date.now()) && localStorage.getItem(name) === stored) localStorage.removeItem(name);
    }
  } catch { /* The unit will warn if browser storage is disabled. */ }

  async function namespace(secret) {
    if (!secret) throw Error("No recovery scope");
    return prefix + encode(await digest("scope:" + secret)) + ":";
  }

  async function open(secret) {
    const scope = await namespace(secret);
    const key = await crypto.subtle.importKey("raw", await digest("backup:" + secret),
      {name: "AES-GCM"}, false, ["encrypt", "decrypt"]);
    // Each page owns its slot. A stale tab can never erase another tab's newer edit.
    const name = scope + id();
    let issued = 0, applied = 0;
    const copies = [];
    for (const other of slots(scope)) {
      const stored = localStorage.getItem(other);
      if (!stored) continue;
      const [expires, iv, ciphertext] = stored.split(".");
      if (!(Number(expires) > Date.now())) continue;
      try {
        const plaintext = await crypto.subtle.decrypt({
          name: "AES-GCM", iv: decode(iv), additionalData: bytes(other + expires),
        }, key, decode(ciphertext));
        const copy = JSON.parse(new TextDecoder().decode(plaintext));
        copies.push({copy, remove() {
          if (localStorage.getItem(other) === stored) localStorage.removeItem(other);
        }});
      } catch { /* Never replay unauthenticated local data. */ }
    }
    return {
      copies,
      async write(copy) {
        const seq = ++issued;
        const expires = String(Date.now() + lifetime);
        const iv = crypto.getRandomValues(new Uint8Array(12));
        const ciphertext = await crypto.subtle.encrypt({
          name: "AES-GCM", iv, additionalData: bytes(name + expires),
        }, key, bytes(JSON.stringify(copy)));
        if (seq > applied) {
          localStorage.setItem(name, [expires, encode(iv), encode(ciphertext)].join("."));
          applied = seq;
        }
      },
      clear() {
        applied = ++issued; // A late encryption must not resurrect an acknowledged draft.
        localStorage.removeItem(name);
      },
    };
  }

  // Unit 39 redirects straight to a receipt, without a copy of the submitted paper.
  const received = document.getElementById("processor-received");
  if (received) {
    for (const secret of JSON.parse(received.textContent)) {
      namespace(secret).then(scope => {
        for (const name of slots(scope)) localStorage.removeItem(name);
      }).catch(() => {});
    }
  }
  return {id, open};
})();
