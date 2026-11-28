"use strict";

// Menüs in der Kopfzeile: nur eines offen, schließen bei Klick daneben oder Escape
const menus = () => document.querySelectorAll("details.menu");
document.addEventListener("toggle", (e) => {
  if (e.target.matches && e.target.matches("details.menu") && e.target.open) {
    menus().forEach((m) => { if (m !== e.target) m.open = false; });
  }
}, true);
document.addEventListener("click", (e) => {
  if (!e.target.closest("details.menu")) menus().forEach((m) => { m.open = false; });
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") menus().forEach((m) => { if (m.open) { m.open = false; m.querySelector("summary").focus(); } });
});

// Bestätigungsdialoge für Formulare mit data-confirm (kein Inline-JS wegen CSP)
document.addEventListener("submit", (e) => {
  const msg = e.target.getAttribute("data-confirm");
  if (msg && !window.confirm(msg)) e.preventDefault();
});

// WAV PCM 16 Bit mono kodieren
function encodeWav(samples, rate) {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, "RIFF"); v.setUint32(4, 36 + samples.length * 2, true); w(8, "WAVE");
  w(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  w(36, "data"); v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buf;
}

// ------------------------------------------------------------ Ansagen
// Alles wird im Browser in Telefonqualität (8 kHz mono WAV) umgewandelt.
// Der Server muss so keine fremden Audioformate parsen.
async function toPhone(audioBuffer) {
  if (audioBuffer.duration > 240) throw new Error("Höchstens 4 Minuten.");
  const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(audioBuffer.duration * 8000)), 8000);
  const src = off.createBufferSource();
  src.buffer = audioBuffer;
  src.connect(off.destination);
  src.start();
  return (await off.startRendering()).getChannelData(0);
}
async function decode(arrayBuffer) {
  const ctx = new AudioContext();
  try { return await ctx.decodeAudioData(arrayBuffer); } finally { ctx.close(); }
}
// Stille am Anfang/Ende entfernen (Klick auf "Stopp") und auf -1 dBFS normalisieren
function tidy(samples) {
  let peak = 0;
  for (const v of samples) peak = Math.max(peak, Math.abs(v));
  if (peak < 0.003) throw new Error("Aufnahme ist stumm. Mikrofon prüfen.");
  const thr = Math.max(0.01, peak * 0.05);
  let a = samples.findIndex((v) => Math.abs(v) > thr);
  let b = samples.length - 1;
  while (b > a && Math.abs(samples[b]) <= thr) b--;
  a = Math.max(0, a - 1600); b = Math.min(samples.length, b + 2400); // 200 ms / 300 ms Rand
  const gain = 0.89 / peak;
  return samples.slice(a, b).map((v) => v * gain);
}
async function uploadWav(action, csrf, samples) {
  const body = new FormData();
  body.append("csrf", csrf);
  body.append("file", new Blob([encodeWav(samples, 8000)], { type: "audio/wav" }), "ansage.wav");
  const r = await fetch(action, { method: "POST", body, credentials: "same-origin" });
  window.location.href = r.url;
}
function play(samples) {
  const ctx = new AudioContext();
  const buf = ctx.createBuffer(1, samples.length, 8000);
  buf.copyToChannel(samples, 0);
  const src = ctx.createBufferSource();
  src.buffer = buf;
  src.connect(ctx.destination);
  src.onended = () => ctx.close();
  src.start();
}

// 1) Datei hochladen
document.querySelectorAll("form[data-audio]").forEach((form) => {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const status = form.querySelector(".status");
    const file = form.querySelector("input[type=file]").files[0];
    if (!file) return;
    if (file.size > 60 * 1024 * 1024) { status.textContent = "Datei zu groß."; return; }
    try {
      status.textContent = "Wird umgewandelt …";
      const samples = await toPhone(await decode(await file.arrayBuffer()));
      status.textContent = "Wird hochgeladen …";
      await uploadWav(form.action, form.querySelector("input[name=csrf]").value, samples);
    } catch (err) {
      status.textContent = err.message && err.message.startsWith("Höchstens") ? err.message : "Die Datei konnte nicht gelesen werden.";
    }
  });
});

// 2) Im Browser aufnehmen (Mikrofon nur auf dieser Seite erlaubt, Permissions-Policy)
document.querySelectorAll("[data-rec]").forEach((box) => {
  const $ = (c) => box.querySelector(c);
  const status = $(".status"), level = $(".level"), bar = $(".level > i");
  const csrf = box.closest("[data-prompt]").querySelector("input[name=csrf]").value;
  let rec = null, stream = null, chunks = [], samples = null, timer = null, meter = null;
  const show = (...cls) => ["rec-start", "rec-stop", "rec-play", "rec-save"].forEach((c) => { $("." + c).hidden = !cls.includes(c); });

  $(".rec-start").addEventListener("click", async () => {
    if (!navigator.mediaDevices || !window.MediaRecorder) { status.textContent = "Dieser Browser kann nicht aufnehmen."; return; }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (e) {
      status.textContent = "Kein Zugriff auf das Mikrofon (Browser-Freigabe prüfen)."; return;
    }
    chunks = [];
    rec = new MediaRecorder(stream);
    rec.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    rec.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      clearInterval(timer);
      if (meter) { meter.close(); meter = null; }
      level.hidden = true;
      try {
        status.textContent = "Wird umgewandelt …";
        samples = tidy(await toPhone(await decode(await new Blob(chunks).arrayBuffer())));
        status.textContent = `Fertig: ${(samples.length / 8000).toFixed(1)} s. Anhören, dann übernehmen oder neu aufnehmen.`;
        show("rec-start", "rec-play", "rec-save");
        $(".rec-start").textContent = "● Neu aufnehmen";
      } catch (e) {
        status.textContent = e.message || "Aufnahme konnte nicht verarbeitet werden.";
        show("rec-start");
      }
    };
    // Pegelanzeige
    meter = new AudioContext();
    const an = meter.createAnalyser();
    meter.createMediaStreamSource(stream).connect(an);
    const data = new Uint8Array(an.fftSize);
    const t0 = Date.now();
    timer = setInterval(() => {
      an.getByteTimeDomainData(data);
      let m = 0;
      for (const v of data) m = Math.max(m, Math.abs(v - 128));
      bar.style.width = Math.min(100, (m / 128) * 140) + "%";
      const sec = (Date.now() - t0) / 1000;
      status.textContent = `Aufnahme läuft: ${sec.toFixed(0)} s`;
      if (sec >= 240) rec.stop();
    }, 100);
    rec.start();
    level.hidden = false;
    show("rec-stop");
  });
  $(".rec-stop").addEventListener("click", () => { if (rec && rec.state === "recording") rec.stop(); });
  $(".rec-play").addEventListener("click", () => { if (samples) play(samples); });
  $(".rec-save").addEventListener("click", async () => {
    if (!samples) return;
    status.textContent = "Wird hochgeladen …";
    await uploadWav(box.getAttribute("data-rec"), csrf, samples);
  });
});

// 3) Text von der KI-Sprachausgabe sprechen lassen
document.querySelectorAll("[data-tts]").forEach((box) => {
  const go = box.querySelector(".tts-go");
  if (!go) return;
  const status = box.querySelector(".status"), audio = box.querySelector("audio"), form = box.querySelector("form");
  const csrf = box.closest("[data-prompt]").querySelector("input[name=csrf]").value;
  go.addEventListener("click", async () => {
    const text = box.querySelector("textarea").value.trim();
    if (!text) { status.textContent = "Bitte Text eingeben."; return; }
    go.disabled = true;
    audio.hidden = true; form.hidden = true;
    status.textContent = "Wird erzeugt …";
    try {
      const r = await fetch("/prompts/tts", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ text }),
      });
      const res = await r.json();
      if (!res.ok) throw new Error(res.error || "Fehler");
      const t0 = Date.now();
      for (;;) {
        await new Promise((ok) => setTimeout(ok, 1000));
        const st = await (await fetch(`/prompts/tts/${res.id}`, { credentials: "same-origin" })).json();
        if (st.state === "done") break;
        if (st.state === "error") throw new Error(st.error);
        if (Date.now() - t0 > 60000) throw new Error("Der KI-Dienst antwortet nicht.");
      }
      audio.src = `/prompts/tts/${res.id}.wav`;
      audio.hidden = false;
      form.querySelector("input[name=id]").value = res.id;
      form.hidden = false;
      status.textContent = "Anhören, dann übernehmen. Gefällt es nicht: Text ändern und neu erzeugen.";
    } catch (e) {
      status.textContent = "Nicht erzeugt: " + e.message;
    } finally {
      go.disabled = false;
    }
  });
});
