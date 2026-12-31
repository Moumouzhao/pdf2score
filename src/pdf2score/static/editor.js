(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const STEPS = ["C", "D", "E", "F", "G", "A", "B"];
  const STEP_SEMITONE = { C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11 };
  const STEP_DIATONIC = { C: 0, D: 1, E: 2, F: 3, G: 4, A: 5, B: 6 };
  const KEY_OPTIONS = [
    [-7, "C♭ / a♭ (-7)"], [-6, "G♭ / e♭ (-6)"], [-5, "D♭ / b♭ (-5)"],
    [-4, "A♭ / f (-4)"], [-3, "E♭ / c (-3)"], [-2, "B♭ / g (-2)"],
    [-1, "F / d (-1)"], [0, "C / a (0)"], [1, "G / e (+1)"],
    [2, "D / b (+2)"], [3, "A / f♯ (+3)"], [4, "E / c♯ (+4)"],
    [5, "B / g♯ (+5)"], [6, "F♯ / d♯ (+6)"], [7, "C♯ / a♯ (+7)"]
  ];

  const ed = {
    outputFile: "",
    model: null,
    hasSourcePdf: false,
    sourceKind: "",
    sourcePdfUrl: "",
    localPdfUrl: "",
    localKind: "",
    hasBackup: false,
    onlyIssues: false,
    selectedNoteId: null,
    pendingUpdates: {},
    pendingDeletes: new Set(),
    pendingAdds: [],
    pendingMeta: {},
    tempAddSeq: 0,
    dirty: false,
    playing: false,
    playTimers: [],
    audioCtx: null,
    playRate: 1.0,
    activeMeasure: null
  };

  function toast(msg, kind) {
    if (window.pdf2scoreToast) window.pdf2scoreToast(msg, kind || "");
  }

  async function readErr(resp) {
    try {
      const data = await resp.json();
      const d = data.detail;
      if (d && typeof d === "object") return d.message || d.code || JSON.stringify(d);
      if (typeof d === "string") return d;
      return data.message || ("HTTP " + resp.status);
    } catch (e) {
      return "HTTP " + resp.status;
    }
  }

  function diatonicIndex(step, octave) {
    return octave * 7 + (STEP_DIATONIC[step] || 0);
  }

  function midiOf(step, alter, octave) {
    return (octave + 1) * 12 + (STEP_SEMITONE[step] || 0) + Number(alter || 0);
  }

  function fromMidi(midi) {
    const m = Math.max(21, Math.min(108, Math.round(midi)));
    const octave = Math.floor(m / 12) - 1;
    const pc = m % 12;
    const map = [
      ["C", 0], ["C", 1], ["D", 0], ["D", 1], ["E", 0], ["F", 0],
      ["F", 1], ["G", 0], ["G", 1], ["A", 0], ["A", 1], ["B", 0]
    ];
    return { step: map[pc][0], alter: map[pc][1], octave };
  }

  function noteLabel(n) {
    if (!n || n.isRest || !n.step) return "休止符";
    const alt = n.alter > 0 ? "♯" : (n.alter < 0 ? "♭" : "");
    return n.step + alt + n.octave;
  }

  function findNote(noteId) {
    if (!ed.model || !noteId) return null;
    for (const m of ed.model.measures || []) {
      for (const n of m.notes || []) {
        if (n.id === noteId) return { measure: m, note: n };
      }
    }
    return null;
  }

  function stopPlayback() {
    ed.playing = false;
    ed.playTimers.forEach((t) => clearTimeout(t));
    ed.playTimers = [];
    ed.activeMeasure = null;
    document.querySelectorAll(".measure-card.playing").forEach((el) => el.classList.remove("playing"));
    const btn = $("edPlayBtn");
    if (btn) btn.textContent = "▶ 试听";
  }

  function ensureAudioCtx() {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return null;
    if (!ed.audioCtx) ed.audioCtx = new Ctx();
    if (ed.audioCtx.state === "suspended") ed.audioCtx.resume().catch(() => {});
    return ed.audioCtx;
  }

  function playPianoTone(ctx, midi, whenSec, durSec) {
    const freq = 440 * Math.pow(2, (midi - 69) / 12);
    const osc = ctx.createOscillator();
    const osc2 = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "triangle";
    osc2.type = "sine";
    osc.frequency.setValueAtTime(freq, whenSec);
    osc2.frequency.setValueAtTime(freq * 2, whenSec);
    const g2 = ctx.createGain();
    g2.gain.setValueAtTime(0.18, whenSec);
    osc2.connect(g2);
    g2.connect(gain);
    osc.connect(gain);
    gain.gain.setValueAtTime(0.0001, whenSec);
    gain.gain.exponentialRampToValueAtTime(0.16, whenSec + 0.015);
    gain.gain.exponentialRampToValueAtTime(0.0008, whenSec + Math.max(0.12, durSec));
    gain.connect(ctx.destination);
    osc.start(whenSec);
    osc2.start(whenSec);
    osc.stop(whenSec + Math.max(0.15, durSec) + 0.05);
    osc2.stop(whenSec + Math.max(0.15, durSec) + 0.05);
  }

  function startPlayback(fromMeasureIndex) {
    stopPlayback();
    if (!ed.model || !ed.model.measures.length) return;
    const ctx = ensureAudioCtx();
    if (!ctx) { toast("当前环境不支持 Web Audio 试听。", "err"); return; }
    const tempoRaw = Number($("edTempo").value || (ed.model.meta && ed.model.meta.tempo) || 100);
    const bpm = Math.max(20, Math.min(320, isNaN(tempoRaw) ? 100 : tempoRaw));
    const secPerBeat = (60 / bpm) / ed.playRate;
    const baseTime = ctx.currentTime + 0.08;
    let cursorSec = 0;

    ed.playing = true;
    $("edPlayBtn").textContent = "■ 停止";
    const startIdx = Math.max(0, fromMeasureIndex || 0);
    for (let i = startIdx; i < ed.model.measures.length; i++) {
      const m = ed.model.measures[i];
      const mStart = cursorSec;
      const mDur = Math.max(0.5, Number(m.expectedBeats || 4)) * secPerBeat;
      const timer = setTimeout(() => {
        document.querySelectorAll(".measure-card.playing").forEach((el) => el.classList.remove("playing"));
        const card = document.querySelector('[data-measure-idx="' + i + '"]');
        if (card) {
          card.classList.add("playing");
          card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      }, mStart * 1000);
      ed.playTimers.push(timer);

      (m.notes || []).forEach((n) => {
        if (n.isRest || n.midi == null) return;
        const when = baseTime + mStart + Number(n.startBeat || 0) * secPerBeat;
        const dur = Math.max(0.14, Number(n.durationBeats || 0.5) * secPerBeat * 0.92);
        playPianoTone(ctx, n.midi, when, dur);
      });
      cursorSec += mDur;
    }
    const endTimer = setTimeout(() => stopPlayback(), (cursorSec + 0.35) * 1000);
    ed.playTimers.push(endTimer);
  }

  function markDirty() {
    ed.dirty = true;
    const flag = $("edDirtyFlag");
    if (flag) flag.classList.remove("hidden");
  }

  function clearPending() {
    ed.pendingUpdates = {};
    ed.pendingDeletes = new Set();
    ed.pendingAdds = [];
    ed.pendingMeta = {};
    ed.dirty = false;
    const flag = $("edDirtyFlag");
    if (flag) flag.classList.add("hidden");
  }

  function staffY(staffNum, step, octave) {
    // Treble bottom line E4 (diatonic 30) -> y=78; Bass bottom line G2 (diatonic 18) -> y=162
    const stepPx = 4.5;
    if (staffNum === 2) {
      return 162 - (diatonicIndex(step, octave) - diatonicIndex("G", 2)) * stepPx;
    }
    return 78 - (diatonicIndex(step, octave) - diatonicIndex("E", 4)) * stepPx;
  }

  function renderMeasureSvg(m) {
    const W = 520;
    const H = 192;
    const leftPad = 24;
    const rightPad = 18;
    const usableW = W - leftPad - rightPad;
    const expBeats = Math.max(1, Number(m.expectedBeats || 4));
    const lines = [];

    // Grand staff lines (warm sepia ink on parchment sheet)
    for (let i = 0; i < 5; i++) {
      const y1 = 78 - i * 9;
      const y2 = 162 - i * 9;
      lines.push('<line x1="8" y1="' + y1 + '" x2="' + (W - 6) + '" y2="' + y1 + '" stroke="#BEB2A0" stroke-width="1"/>');
      lines.push('<line x1="8" y1="' + y2 + '" x2="' + (W - 6) + '" y2="' + y2 + '" stroke="#BEB2A0" stroke-width="1"/>');
    }
    lines.push('<line x1="8" y1="42" x2="8" y2="162" stroke="#8C7E6D" stroke-width="1.4"/>');
    lines.push('<line x1="' + (W - 6) + '" y1="42" x2="' + (W - 6) + '" y2="162" stroke="#8C7E6D" stroke-width="1.4"/>');
    lines.push('<text x="11" y="72" font-size="22" fill="#76675B" font-family="Georgia,serif">𝄞</text>');
    lines.push('<text x="11" y="150" font-size="20" fill="#76675B" font-family="Georgia,serif">𝄢</text>');

    (m.notes || []).forEach((n) => {
      if (n.isRest || !n.step || n.octave == null) return;
      const x = leftPad + 16 + Math.min(0.98, Math.max(0, Number(n.startBeat || 0) / expBeats)) * (usableW - 22);
      const y = staffY(n.staff, n.step, n.octave);
      const isSelected = n.id === ed.selectedNoteId;
      const hasWarn = (n.warnings || []).length > 0;
      const isHollow = n.type === "whole" || n.type === "half";
      const fill = isHollow ? "#F7F3EA" : (hasWarn ? "#8C3632" : "#2F241D");
      const stroke = hasWarn ? "#8C3632" : "#2F241D";

      // Ledger lines (best effort)
      const topLine = n.staff === 2 ? 126 : 42;
      const botLine = n.staff === 2 ? 162 : 78;
      for (let ly = topLine - 9; ly >= y - 2 && ly > 4; ly -= 9) {
        lines.push('<line x1="' + (x - 8) + '" y1="' + ly + '" x2="' + (x + 8) + '" y2="' + ly + '" stroke="#9C8F7E" stroke-width="1"/>');
      }
      for (let ly = botLine + 9; ly <= y + 2 && ly < H - 4; ly += 9) {
        lines.push('<line x1="' + (x - 8) + '" y1="' + ly + '" x2="' + (x + 8) + '" y2="' + ly + '" stroke="#9C8F7E" stroke-width="1"/>');
      }

      const stemUp = y >= (n.staff === 2 ? 144 : 60);
      const stemEnd = stemUp ? y - 24 : y + 24;
      const stemX = stemUp ? x + 5 : x - 5;
      lines.push(
        '<g class="note-hit' + (isSelected ? " selected" : "") + '" data-note-id="' + esc(n.id) + '">' +
        (n.type !== "whole"
          ? '<line class="note-stem" x1="' + stemX + '" y1="' + y + '" x2="' + stemX + '" y2="' + stemEnd + '" stroke="' + stroke + '" stroke-width="1.25"/>'
          : "") +
        '<ellipse class="note-head" cx="' + x + '" cy="' + y + '" rx="5.2" ry="3.8" transform="rotate(-18 ' + x + ' ' + y + ')" fill="' + fill + '" stroke="' + stroke + '" stroke-width="1.35"/>' +
        (n.alter > 0 ? '<text x="' + (x - 13) + '" y="' + (y + 4) + '" font-size="11" fill="#4A392E">♯</text>' : "") +
        (n.alter < 0 ? '<text x="' + (x - 13) + '" y="' + (y + 4) + '" font-size="11" fill="#4A392E">♭</text>' : "") +
        (n.fingering ? '<text x="' + (x - 3) + '" y="' + (y - 11) + '" font-size="10.5" font-weight="600" fill="#B86E1D" font-family="ui-monospace,monospace">' + esc(n.fingering) + "</text>" : "") +
        ((n.ties || []).includes("start") ? '<path d="M ' + (x + 5) + ' ' + (y + 5) + ' Q ' + (x + 16) + ' ' + (y + 12) + ' ' + (x + 26) + ' ' + (y + 5) + '" fill="none" stroke="#3E9B99" stroke-width="1.2"/>' : "") +
        '<circle cx="' + x + '" cy="' + y + '" r="10" fill="transparent"/>' +
        "</g>"
      );
    });
    return '<svg class="measure-svg" viewBox="0 0 ' + W + " " + H + '" xmlns="http://www.w3.org/2000/svg">' + lines.join("") + "</svg>";
  }

  function renderMetaControls() {
    if (!ed.model) return;
    const m = ed.model.meta || {};
    $("edTitle").textContent = m.title || ed.outputFile;
    $("edTempo").value = m.tempo != null ? Math.round(m.tempo) : "";
    const keySel = $("edKey");
    keySel.innerHTML = '<option value="">未设定</option>' + KEY_OPTIONS.map((p) => (
      '<option value="' + p[0] + '">' + esc(p[1]) + "</option>"
    )).join("");
    keySel.value = m.keyFifths != null ? String(m.keyFifths) : "";
    const timeSel = $("edTime");
    if (m.timeBeats && m.timeBeatType) {
      const v = m.timeBeats + "/" + m.timeBeatType;
      if (!Array.from(timeSel.options).some((o) => o.value === v)) {
        const opt = document.createElement("option");
        opt.value = v;
        opt.textContent = v;
        timeSel.appendChild(opt);
      }
      timeSel.value = v;
    } else {
      timeSel.value = "";
    }
    $("edRestoreBtn").disabled = !ed.hasBackup;
  }

  function renderScore() {
    if (!ed.model) return;
    const s = ed.model.summary || {};
    const diags = ed.model.diagnostics || [];
    $("edSummaryStrip").innerHTML = [
      '<span class="pill">parts ' + esc(s.partCount) + "</span>",
      '<span class="pill">staves ' + esc(s.staffCount) + "</span>",
      '<span class="pill">小节 ' + esc(s.measureCount) + "</span>",
      '<span class="pill">音符 ' + esc(s.noteCount) + "</span>",
      '<span class="pill">指法 ' + esc(s.validFingerings) + "</span>",
      (s.invalidFingerings > 0 ? '<span class="pill warn">无效指法 ' + esc(s.invalidFingerings) + "</span>" : ""),
      (s.unmatchedTies > 0 ? '<span class="pill warn">未闭合连线 ' + esc(s.unmatchedTies) + "</span>" : ""),
      (s.outOfRangeNotes > 0 ? '<span class="pill warn">超音域 ' + esc(s.outOfRangeNotes) + "</span>" : ""),
      '<span class="pill' + (diags.length ? " warn" : "") + '">诊断 ' + diags.length + "</span>"
    ].filter(Boolean).join("");

    const list = $("edMeasures");
    const items = (ed.model.measures || []).filter((m) => !ed.onlyIssues || (m.issues || []).length > 0);
    if (!items.length) {
      list.innerHTML = '<div class="empty">' + (ed.onlyIssues ? "没有检测到异常小节。" : "未解析到小节内容。") + "</div>";
      renderInspector();
      return;
    }
    list.innerHTML = items.map((m) => {
      const hasIssue = (m.issues || []).length > 0;
      const issueBadges = (m.issues || []).slice(0, 3).map((iss) => (
        '<span class="m-issue">' + esc(iss.message) + "</span>"
      )).join(" ");
      return '<div class="measure-card' + (hasIssue ? " has-issue" : "") + '" data-measure-idx="' + m.index + '">' +
        '<div class="measure-head">' +
          '<span><span class="m-num">第 ' + esc(m.number) + " 小节</span> · " + esc(m.beats) + "/" + esc(m.beatType) + "</span>" +
          "<span>" + issueBadges +
            ' <button class="btn small" type="button" data-add-note-m="' + m.index + '" title="在本小节补加一个四分音符 C4">+ 补音</button>' +
            ' <button class="btn small" type="button" data-play-from="' + m.index + '">▶</button></span>' +
        "</div>" +
        renderMeasureSvg(m) +
      "</div>";
    }).join("");
    renderInspector();
  }

  function renderInspector() {
    const bar = $("edInspector");
    const found = findNote(ed.selectedNoteId);
    if (!found) {
      bar.innerHTML = '<span class="muted">点击任意五线谱音符即可修改音高、谱表、指法（1–5）、连线或删除噪点；修改后点击右上角「保存更改」。</span>';
      return;
    }
    const n = found.note;
    const fings = ["", "1", "2", "3", "4", "5"].map((f) => (
      '<button class="fing-btn' + ((n.fingering || "") === f ? " active" : "") + '" type="button" data-ins-fing="' + f + '">' + (f || "×") + "</button>"
    )).join("");
    bar.innerHTML =
      '<span class="ins-group"><strong>' + esc(noteLabel(n)) + '</strong> <span class="muted mono">' + esc(n.id) + "</span></span>" +
      '<span class="ins-group">' +
        '<button class="btn small" type="button" data-ins-shift="-12">-8度</button>' +
        '<button class="btn small" type="button" data-ins-shift="-1">-半音</button>' +
        '<button class="btn small" type="button" data-ins-shift="1">+半音</button>' +
        '<button class="btn small" type="button" data-ins-shift="12">+8度</button>' +
      "</span>" +
      '<span class="ins-group">谱表 ' +
        '<select id="insStaff"><option value="1"' + (n.staff === 1 ? " selected" : "") + '>右手 1</option>' +
        '<option value="2"' + (n.staff === 2 ? " selected" : "") + ">左手 2</option></select>" +
      "</span>" +
      '<span class="ins-group">指法 ' + fings + "</span>" +
      '<span class="ins-group">' +
        ((n.ties || []).length ? '<button class="btn small" type="button" data-ins-clear-tie="1">清除连线</button>' : "") +
        '<button class="btn small danger" type="button" data-ins-delete="1">删除噪点</button>' +
      "</span>";
  }

  function queueNoteUpdate(noteId, patch) {
    const found = findNote(noteId);
    if (!found) return;
    const n = found.note;
    if (n._tempAddRef) {
      Object.assign(n._tempAddRef, patch);
    } else {
      const prev = ed.pendingUpdates[noteId] || { id: noteId };
      Object.assign(prev, patch);
      ed.pendingUpdates[noteId] = prev;
    }
    if (patch.step != null) n.step = patch.step;
    if (patch.alter != null) n.alter = Number(patch.alter);
    if (patch.octave != null) n.octave = Number(patch.octave);
    if (n.step && n.octave != null) n.midi = midiOf(n.step, n.alter, n.octave);
    if (patch.staff != null) n.staff = Number(patch.staff);
    if (patch.fingering !== undefined) n.fingering = patch.fingering;
    if (patch.clearTies) n.ties = [];
    markDirty();
    renderScore();
  }

  function addNoteToMeasure(measureIdx) {
    if (!ed.model) return;
    const m = (ed.model.measures || []).find((item) => item.index === measureIdx);
    if (!m) return;
    const tempSpec = {
      partIndex: 0,
      measureIndex: measureIdx,
      step: "C",
      alter: 0,
      octave: 4,
      staff: 1,
      type: "quarter",
      durationBeats: 1.0,
      fingering: ""
    };
    ed.pendingAdds.push(tempSpec);
    ed.tempAddSeq += 1;
    const tempId = "new-" + ed.tempAddSeq;
    const existingEnds = (m.notes || []).map((n) => Number(n.startBeat || 0) + Number(n.durationBeats || 0));
    const startBeat = Math.min(Math.max(0, Number(m.expectedBeats || 4) - 0.5), existingEnds.length ? Math.max(...existingEnds) : 0);
    m.notes.push({
      id: tempId,
      partIndex: 0,
      staff: 1,
      rawStaff: 1,
      voice: "1",
      isRest: false,
      isChord: false,
      step: "C",
      alter: 0,
      octave: 4,
      midi: midiOf("C", 0, 4),
      durationBeats: 1.0,
      startBeat: startBeat,
      type: "quarter",
      fingering: "",
      ties: [],
      warnings: [],
      _tempAddRef: tempSpec
    });
    ed.selectedNoteId = tempId;
    markDirty();
    renderScore();
    const ctx = ensureAudioCtx();
    if (ctx) playPianoTone(ctx, midiOf("C", 0, 4), ctx.currentTime + 0.01, 0.3);
    toast("已补加 C4，可直接调整音高或指法后保存。", "");
  }

  function renderPdfPane() {
    const frame = $("edPdfFrame");
    const imgWrap = $("edImgWrap");
    const img = $("edSourceImg");
    const empty = $("edPdfEmpty");
    const activeUrl = ed.localPdfUrl || ed.sourcePdfUrl;
    const activeKind = ed.localPdfUrl ? ed.localKind : ed.sourceKind;
    if (activeUrl && activeKind === "image" && imgWrap && img) {
      frame.src = "about:blank";
      frame.classList.add("hidden");
      img.src = activeUrl;
      imgWrap.classList.remove("hidden");
      empty.classList.add("hidden");
    } else if (activeUrl) {
      if (imgWrap && img) { img.removeAttribute("src"); imgWrap.classList.add("hidden"); }
      frame.src = activeUrl;
      frame.classList.remove("hidden");
      empty.classList.add("hidden");
    } else {
      frame.src = "about:blank";
      frame.classList.add("hidden");
      if (imgWrap && img) { img.removeAttribute("src"); imgWrap.classList.add("hidden"); }
      empty.classList.remove("hidden");
    }
  }

  async function saveEdits(extraPayload) {
    const payload = {
      outputFile: ed.outputFile,
      noteUpdates: Object.values(ed.pendingUpdates),
      deleteNotes: Array.from(ed.pendingDeletes),
      addNotes: ed.pendingAdds,
      meta: Object.keys(ed.pendingMeta).length ? ed.pendingMeta : null,
      autoFix: !!(extraPayload && extraPayload.autoFix),
      mergePianoParts: true,
      fixOutOfRange: !!(extraPayload && extraPayload.fixOutOfRange)
    };
    const resp = await fetch("/api/score/edit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    if (!resp.ok) { toast("保存失败：" + await readErr(resp), "err"); return false; }
    const data = await resp.json();
    ed.model = data.model;
    ed.hasBackup = !!data.hasBackup;
    ed.selectedNoteId = null;
    clearPending();
    renderMetaControls();
    renderScore();
    const actions = (data.report && data.report.actions) || [];
    toast(actions.length ? ("已保存：" + actions.slice(0, 3).join("；")) : "已保存。", "ok");
    if (window.pdf2scoreRefreshHistory) window.pdf2scoreRefreshHistory();
    return true;
  }

  async function restoreBackup() {
    const resp = await fetch("/api/score/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ outputFile: ed.outputFile })
    });
    if (!resp.ok) { toast("还原失败：" + await readErr(resp), "err"); return; }
    const data = await resp.json();
    ed.model = data.model;
    ed.selectedNoteId = null;
    clearPending();
    renderMetaControls();
    renderScore();
    toast("已还原为编辑前原版。", "ok");
    if (window.pdf2scoreRefreshHistory) window.pdf2scoreRefreshHistory();
  }

  async function runCompareBackup() {
    const box = $("edAssistBox");
    const resp = await fetch("/api/score/compare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ outputFile: ed.outputFile, against: "backup" })
    });
    if (!resp.ok) { toast(await readErr(resp), "err"); return; }
    const data = await resp.json();
    if (!data.diffMeasureCount) {
      box.innerHTML = "<strong>对比结果（" + esc(data.label) + "）</strong>：当前版本与原版逐小节完全一致。";
    } else {
      const items = (data.diffs || []).slice(0, 12).map((d) => (
        "<li>第 " + d.measure + " 小节：音符 " + d.otherNotes + " → " + d.currentNotes +
        "，指法 " + d.otherFingerings + " → " + d.currentFingerings +
        "，音高集合差异 " + d.pitchDelta + "</li>"
      )).join("");
      box.innerHTML = "<strong>对比结果（" + esc(data.label) + "，共 " + data.diffMeasureCount + " 个小节有差异）</strong><ul>" + items + "</ul>";
    }
    box.classList.remove("hidden");
  }

  async function runAiAssist(mode) {
    const box = $("edAssistBox");
    box.innerHTML = "正在请求 AI 辅助（" + (mode === "metadata" ? "提取元信息" : "诊断异常小节") + "）…";
    box.classList.remove("hidden");
    const resp = await fetch("/api/score/ai-assist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ outputFile: ed.outputFile, mode })
    });
    if (!resp.ok) {
      box.innerHTML = "<strong>AI 辅助未完成</strong>：" + esc(await readErr(resp));
      return;
    }
    const data = await resp.json();
    if (mode === "metadata") {
      const md = data.metadata || {};
      box.innerHTML = "<strong>AI 元信息建议</strong>：" +
        "曲名 " + esc(md.title || "—") + " · 速度 " + esc(md.tempoBpm || "—") +
        " BPM · 调号 fifths=" + esc(md.keyFifths != null ? md.keyFifths : "—") +
        " · 拍号 " + esc(md.timeBeats ? (md.timeBeats + "/" + md.timeBeatType) : "—") +
        ' <button class="btn small primary" type="button" id="edApplyAiMeta">采纳并填入</button>' +
        (md.notes ? '<div class="muted" style="margin-top:4px">' + esc(md.notes) + "</div>" : "");
      const btn = $("edApplyAiMeta");
      if (btn) btn.onclick = () => {
        if (md.tempoBpm != null) { $("edTempo").value = md.tempoBpm; ed.pendingMeta.tempo = md.tempoBpm; }
        if (md.keyFifths != null) { $("edKey").value = String(md.keyFifths); ed.pendingMeta.keyFifths = md.keyFifths; }
        if (md.timeBeats && md.timeBeatType) {
          ed.pendingMeta.timeBeats = md.timeBeats;
          ed.pendingMeta.timeBeatType = md.timeBeatType;
        }
        if (md.title) ed.pendingMeta.title = md.title;
        markDirty();
        toast("已填入建议元信息，请点击“保存更改”。", "ok");
      };
    } else {
      const list = data.suggestions || [];
      if (!list.length) {
        box.innerHTML = "<strong>AI 异常诊断</strong>：当前目标小节暂无额外修改建议。";
        return;
      }
      box.innerHTML = "<strong>AI 修正建议（" + list.length + " 条）</strong>" +
        list.map((s, idx) => (
          '<div class="ai-sugg-item">' +
          "<span>第 " + esc(s.measure) + " 小节 · <code>" + esc(s.noteId) + "</code> · " +
          esc(s.action) + " — " + esc(s.reason) + "</span>" +
          '<button class="btn small" type="button" data-ai-apply="' + idx + '">应用</button>' +
          "</div>"
        )).join("");
      box.querySelectorAll("[data-ai-apply]").forEach((btn) => {
        btn.onclick = () => {
          const s = list[Number(btn.getAttribute("data-ai-apply"))];
          if (!s) return;
          if (s.action === "delete_note") {
            ed.pendingDeletes.add(s.noteId);
            const found = findNote(s.noteId);
            if (found) found.note.isRest = true;
            markDirty();
            renderScore();
          } else {
            queueNoteUpdate(s.noteId, s.patch || {});
          }
          btn.disabled = true;
          btn.textContent = "已应用";
          toast("已应用建议，记得点击“保存更改”。", "ok");
        };
      });
    }
  }

  async function openEditor(outputFile) {
    stopPlayback();
    if (ed.localPdfUrl) { URL.revokeObjectURL(ed.localPdfUrl); ed.localPdfUrl = ""; }
    ed.outputFile = outputFile;
    ed.selectedNoteId = null;
    clearPending();
    $("edAssistBox").classList.add("hidden");
    $("editorOverlay").classList.remove("hidden");

    const resp = await fetch("/api/score?file=" + encodeURIComponent(outputFile));
    if (!resp.ok) {
      toast("无法加载乐谱：" + await readErr(resp), "err");
      $("editorOverlay").classList.add("hidden");
      return;
    }
    const data = await resp.json();
    ed.model = data.model;
    ed.hasSourcePdf = !!data.hasSourcePdf;
    ed.sourceKind = data.sourceKind || "";
    ed.sourcePdfUrl = data.sourcePdfUrl || "";
    ed.hasBackup = !!data.hasBackup;
    renderMetaControls();
    renderPdfPane();
    renderScore();
  }

  function closeEditor() {
    stopPlayback();
    $("editorOverlay").classList.add("hidden");
  }

  function mountEvents() {
    if (!$("editorOverlay")) return;
    $("edCloseBtn").addEventListener("click", closeEditor);
    $("edPlayBtn").addEventListener("click", () => {
      if (ed.playing) stopPlayback();
      else startPlayback(0);
    });
    $("edRateSelect").addEventListener("change", (ev) => {
      ed.playRate = Number(ev.target.value || 1);
    });
    $("edAutoFixBtn").addEventListener("click", () => saveEdits({ autoFix: true }));
    $("edSaveBtn").addEventListener("click", () => saveEdits());
    $("edRestoreBtn").addEventListener("click", restoreBackup);
    $("edCompareBtn").addEventListener("click", runCompareBackup);
    $("edAiMetaBtn").addEventListener("click", () => runAiAssist("metadata"));
    $("edAiDiagBtn").addEventListener("click", () => runAiAssist("diagnose"));
    $("edOnlyIssuesBtn").addEventListener("click", () => {
      ed.onlyIssues = !ed.onlyIssues;
      $("edOnlyIssuesBtn").textContent = ed.onlyIssues ? "显示全部小节" : "仅看异常小节";
      renderScore();
    });
    $("edTempo").addEventListener("change", (ev) => {
      const v = Number(ev.target.value);
      if (v >= 20 && v <= 320) { ed.pendingMeta.tempo = Math.round(v); markDirty(); }
    });
    $("edKey").addEventListener("change", (ev) => {
      if (ev.target.value !== "") { ed.pendingMeta.keyFifths = Number(ev.target.value); markDirty(); }
    });
    $("edTime").addEventListener("change", (ev) => {
      const parts = ev.target.value.split("/");
      if (parts.length === 2) {
        ed.pendingMeta.timeBeats = Number(parts[0]);
        ed.pendingMeta.timeBeatType = Number(parts[1]);
        markDirty();
      }
    });
    $("edPickLocalPdfBtn").addEventListener("click", () => $("edLocalPdfInput").click());
    $("edLocalPdfInput").addEventListener("change", (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      if (ed.localPdfUrl) URL.revokeObjectURL(ed.localPdfUrl);
      ed.localPdfUrl = URL.createObjectURL(file);
      ed.localKind = /\.(png|jpe?g)$/i.test(file.name) ? "image" : "pdf";
      renderPdfPane();
      ev.target.value = "";
    });
    $("edMeasures").addEventListener("click", (ev) => {
      const addBtn = ev.target.closest("[data-add-note-m]");
      if (addBtn) {
        addNoteToMeasure(Number(addBtn.getAttribute("data-add-note-m")));
        return;
      }
      const playBtn = ev.target.closest("[data-play-from]");
      if (playBtn) {
        startPlayback(Number(playBtn.getAttribute("data-play-from")));
        return;
      }
      const hit = ev.target.closest("[data-note-id]");
      if (hit) {
        ed.selectedNoteId = hit.getAttribute("data-note-id");
        renderScore();
      }
    });
    window.addEventListener("keydown", (ev) => {
      const overlay = $("editorOverlay");
      if (!overlay || overlay.classList.contains("hidden")) return;
      const tag = (ev.target && ev.target.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") {
        if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
          ev.preventDefault();
          saveEdits();
        }
        return;
      }
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
        ev.preventDefault();
        saveEdits();
        return;
      }
      if (ev.key === "Escape") {
        if (ed.selectedNoteId) { ed.selectedNoteId = null; renderScore(); }
        else closeEditor();
        return;
      }
      if (ev.key === " ") {
        ev.preventDefault();
        if (ed.playing) stopPlayback();
        else startPlayback(0);
        return;
      }
      if (!ed.selectedNoteId) return;
      if (ev.key === "ArrowUp" || ev.key === "ArrowDown") {
        ev.preventDefault();
        const found = findNote(ed.selectedNoteId);
        if (!found || found.note.midi == null) return;
        const step = (ev.shiftKey ? 12 : 1) * (ev.key === "ArrowUp" ? 1 : -1);
        const next = fromMidi(found.note.midi + step);
        queueNoteUpdate(ed.selectedNoteId, next);
        const ctx = ensureAudioCtx();
        if (ctx) playPianoTone(ctx, midiOf(next.step, next.alter, next.octave), ctx.currentTime + 0.01, 0.3);
        return;
      }
      if (["1", "2", "3", "4", "5"].includes(ev.key)) {
        queueNoteUpdate(ed.selectedNoteId, { fingering: ev.key });
        return;
      }
      if (ev.key === "0") {
        queueNoteUpdate(ed.selectedNoteId, { fingering: "" });
        return;
      }
      if (ev.key === "Delete" || ev.key === "Backspace") {
        ev.preventDefault();
        const found = findNote(ed.selectedNoteId);
        if (!found) return;
        if (found.note._tempAddRef) {
          ed.pendingAdds = ed.pendingAdds.filter((a) => a !== found.note._tempAddRef);
          found.measure.notes = found.measure.notes.filter((n) => n.id !== ed.selectedNoteId);
        } else {
          ed.pendingDeletes.add(ed.selectedNoteId);
          found.note.isRest = true;
        }
        ed.selectedNoteId = null;
        markDirty();
        renderScore();
      }
    });
    $("edInspector").addEventListener("click", (ev) => {
      if (!ed.selectedNoteId) return;
      const shiftBtn = ev.target.closest("[data-ins-shift]");
      if (shiftBtn) {
        const found = findNote(ed.selectedNoteId);
        if (!found || found.note.midi == null) return;
        const next = fromMidi(found.note.midi + Number(shiftBtn.getAttribute("data-ins-shift")));
        queueNoteUpdate(ed.selectedNoteId, next);
        const ctx = ensureAudioCtx();
        if (ctx) playPianoTone(ctx, midiOf(next.step, next.alter, next.octave), ctx.currentTime + 0.01, 0.35);
        return;
      }
      const fingBtn = ev.target.closest("[data-ins-fing]");
      if (fingBtn) {
        queueNoteUpdate(ed.selectedNoteId, { fingering: fingBtn.getAttribute("data-ins-fing") });
        return;
      }
      if (ev.target.closest("[data-ins-clear-tie]")) {
        queueNoteUpdate(ed.selectedNoteId, { clearTies: true });
        return;
      }
      if (ev.target.closest("[data-ins-delete]")) {
        const found = findNote(ed.selectedNoteId);
        if (!found) return;
        ed.pendingDeletes.add(ed.selectedNoteId);
        found.note.isRest = true;
        ed.selectedNoteId = null;
        markDirty();
        renderScore();
      }
    });
    $("edInspector").addEventListener("change", (ev) => {
      if (ev.target.id === "insStaff" && ed.selectedNoteId) {
        queueNoteUpdate(ed.selectedNoteId, { staff: Number(ev.target.value) });
      }
    });
  }

  window.pdf2scoreOpenEditor = openEditor;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mountEvents);
  else mountEvents();
})();
