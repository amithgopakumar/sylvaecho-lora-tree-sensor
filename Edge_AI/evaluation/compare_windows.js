// Paste into the browser console on an Edge Impulse Studio page (logged in).
// Compares the 1 s chainsaw model (project 1183875, run C2) with the longer-window model in
// project 1184393 on the SAME test audio, using the "Classify all" results of both projects.
// Every sample's chainsaw probability = mean over its windows (1 window for 1 s and 3 s models,
// 3 overlapping windows for a 2 s model on 3 s clips).
// IMP selects the impulse in project 1184393: 1 = W3 (3 s window), 2 = W2 (2 s window).
(async (IMP = 1) => {
  const P1 = 1183875, PW = 1184393, TH = 0.5;
  const get = async (id, q = '') => (await fetch(`/v1/api/${id}/classify/all/result${q}`).then(r => r.json()))
    .result.map(s => ({ name: s.sample.filename, label: s.sample.label,
                        ps: s.classifications[0].result.map(x => x.chainsaw) }));
  const mean = a => a.reduce((x, y) => x + y, 0) / a.length;
  const auc = (pos, neg) => {
    const all = pos.map(s => [s, 1]).concat(neg.map(s => [s, 0])).sort((a, b) => a[0] - b[0]);
    let sumPos = 0, i = 0;
    while (i < all.length) {
      let j = i; while (j < all.length && all[j][0] === all[i][0]) j++;
      const avg = (i + j + 1) / 2; for (let k = i; k < j; k++) if (all[k][1]) sumPos += avg; i = j;
    }
    return (sumPos - pos.length * (pos.length + 1) / 2) / (pos.length * neg.length);
  };
  const score = items => {   // items: [{label, p}]
    const pos = items.filter(x => x.label === 'chainsaw').map(x => x.p);
    const neg = items.filter(x => x.label !== 'chainsaw').map(x => x.p);
    const tp = pos.filter(p => p >= TH).length, fp = neg.filter(p => p >= TH).length;
    return { n: items.length, acc: +(100 * (tp + neg.length - fp) / items.length).toFixed(1),
             recall: +(100 * tp / pos.length).toFixed(1), falseAlarm: +(100 * fp / neg.length).toFixed(1),
             auc: +auc(pos, neg).toFixed(3) };
  };
  const keyOf = n => {
    let m;
    if ((m = n.match(/rfcx3?_.*_([0-9a-f]{8})_(\d+)(?:_s\d+)?$/))) return 'R:' + m[1] + '_' + m[2];
    if ((m = n.match(/esc3?_(.*?)_(\d-\d+-[A-Z]-\d+)_[sw]\d+$/))) return 'E:' + m[1] + ':' + m[2];
    if ((m = n.match(/bee3?_(.+)_[sw]\d+$/))) return 'B:' + m[1];
    return 'X:' + n;
  };
  const group = rows => {
    const g = {};
    for (const r of rows) { const k = keyOf(r.name); (g[k] = g[k] || { label: r.label, ps: [] }).ps.push(...r.ps); }
    return g;
  };
  const one = await get(P1), win = await get(PW, `?impulseId=${IMP}`);
  const g1 = group(one), gw = group(win);
  const common = Object.keys(gw).filter(k => g1[k]);
  const pick = (g, keys) => keys.map(k => ({ label: g[k].label, p: mean(g[k].ps) }));
  const rf = common.filter(k => k.startsWith('R:'));
  const vote1 = rf.map(k => ({ label: g1[k].label,
    p: g1[k].ps.filter(p => p >= TH).length >= Math.ceil(g1[k].ps.length / 2 + 0.01) ? 1 : 0 }));
  const cat = (g, c) => Object.keys(g).filter(k => k.startsWith('E:' + c + ':'));
  const faCat = {};
  for (const c of ['engine', 'helicopter', 'airplane', 'hand_saw', 'cow', 'insects']) {
    const a = cat(g1, c), b = cat(gw, c);
    faCat[c] = { oneSec: `${a.filter(k => mean(g1[k].ps) >= TH).length}/${a.length}`,
                 window: `${b.filter(k => mean(gw[k].ps) >= TH).length}/${b.length}` };
  }
  const closeUp = g => { const ks = cat(g, 'chainsaw'); return `${ks.filter(k => mean(g[k].ps) >= TH).length}/${ks.length}`; };
  const perWindow = rows => score(rows.flatMap(r => r.ps.map(p => ({ label: r.label, p }))));
  const perSample = rows => score(rows.map(r => ({ label: r.label, p: mean(r.ps) })));
  return JSON.stringify({
    windowsPerSample: { oneSec: mean(one.map(r => r.ps.length)), window: mean(win.map(r => r.ps.length)) },
    perDecision: { oneSec: perWindow(one), windowModel_perWindow: perWindow(win), windowModel_perSample: perSample(win) },
    rfcxSameClips: { clips: rf.length, oneSec_mean: score(pick(g1, rf)), oneSec_vote: score(vote1), window: score(pick(gw, rf)) },
    perRecording_all: { recordings: common.length, oneSec: score(pick(g1, common)), window: score(pick(gw, common)) },
    closeUpEscChainsaw_recall_perRecording: { oneSec: closeUp(g1), window: closeUp(gw) },
    falseAlarms_perRecording: faCat,
  });
})();
