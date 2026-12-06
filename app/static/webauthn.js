// Passkeys (WebAuthn) for the sign-in page and Settings: JSON options from the server in, JSON credential out.
"use strict";
(function () {
  const b64u = {
    toBuf(s) {
      const b = atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4));
      return Uint8Array.from(b, (c) => c.charCodeAt(0)).buffer;
    },
    fromBuf(buf) {
      let s = "";
      for (const byte of new Uint8Array(buf)) s += String.fromCharCode(byte);
      return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    },
  };
  const ids = (list) => (list || []).map((c) => ({ ...c, id: b64u.toBuf(c.id) }));

  function toJSON(cred) {
    if (typeof cred.toJSON === "function") {
      try { return cred.toJSON(); } catch (e) { /* fall through */ }
    }
    const r = cred.response, out = { id: cred.id, rawId: b64u.fromBuf(cred.rawId), type: cred.type,
      clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {},
      authenticatorAttachment: cred.authenticatorAttachment || undefined, response: {} };
    for (const k of ["clientDataJSON", "attestationObject", "authenticatorData", "signature", "userHandle"]) {
      if (r[k]) out.response[k] = b64u.fromBuf(r[k]);
    }
    if (r.getTransports) out.response.transports = r.getTransports();
    return out;
  }

  window.passkeys = {
    supported: () => !!(window.PublicKeyCredential && window.isSecureContext),
    async create(o) {
      const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON
        ? PublicKeyCredential.parseCreationOptionsFromJSON(o)
        : { ...o, challenge: b64u.toBuf(o.challenge), user: { ...o.user, id: b64u.toBuf(o.user.id) },
            excludeCredentials: ids(o.excludeCredentials) };
      return toJSON(await navigator.credentials.create({ publicKey }));
    },
    async get(o) {
      const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON
        ? PublicKeyCredential.parseRequestOptionsFromJSON(o)
        : { ...o, challenge: b64u.toBuf(o.challenge), allowCredentials: ids(o.allowCredentials) };
      return toJSON(await navigator.credentials.get({ publicKey }));
    },
  };
})();
