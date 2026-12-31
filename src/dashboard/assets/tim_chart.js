// TIM-Chart: interactive candles with labelled level segments (read-only, no orders).
// Data: /api/chart/live?symbol=&tf= (src/dashboard/chart_live.py). Library: TradingView
// Lightweight Charts 4.2.3 (Apache 2.0), served locally from /assets/chart/.
(() => {
  'use strict';
  const host = document.getElementById('tc-live');
  if (!host || !window.LightweightCharts) return;
  const LWC = window.LightweightCharts;
  // Version of this script as the page loaded it (?v= in the script tag). The API answer names the version
  // the server runs now; a tab left open across an update reloads itself once, otherwise it keeps drawing
  // with the old code for hours (Uzi 30.10.2026: no position boxes after the merge).
  const SCRIPT_VERSION = (() => {
    try { return new URL(document.currentScript.src).searchParams.get('v') || ''; } catch (error) { return ''; }
  })();
  function reloadOnNewVersion(version) {
    if (!version || !SCRIPT_VERSION || version === SCRIPT_VERSION) return false;
    try {
      if (sessionStorage.getItem('tim-chart-reloaded') === version) return false;  // never a reload loop
      sessionStorage.setItem('tim-chart-reloaded', version);
    } catch (error) { return false; }
    location.reload();
    return true;
  }
  // Two charts side by side (Uzi 09.11.2026): the page holds two panes, each one is a full chart of its own
  // (coin, timeframe, market, layout). PANE is '' for the first and '-2' for the second; it is the suffix of
  // the element ids and of the browser memory, so the two never overwrite each other. The first pane keeps
  // coin and timeframe in the address, the second one in localStorage.
  const SPLIT_STORE = 'tim-chart-split-v1';
  // A page that shows one fixed TIM layout (the chart reading, Uzi 23.11.2026) keeps its own browser memory
  // (data-space), so its choices never change the normal chart page, and starts on that layout (data-layout).
  const SPACE = host.dataset.space ? '-' + host.dataset.space : '';
  const START_LAYOUT = host.dataset.layout || '';
  // Named lines the page hands over (the market read on /desk, Uzi 16.12.2026: every line says what it is):
  // [{price, title, color, dashed, width}], drawn on the candles with the name beside the price axis.
  const pageLines = raw => { try { const v = JSON.parse(raw || '[]'); return Array.isArray(v) ? v : []; } catch (error) { return []; } };
  const PANE2_STORE = 'tim-chart-pane2-v1';
  let secondPane = null;
  function setSplit(on) {
    const pane = document.getElementById('tc-pane-2');
    const wrap = document.getElementById('tc-split');
    if (!pane || !wrap) return;
    pane.hidden = !on;
    wrap.classList.toggle('tc-split--on', on);
    host.querySelectorAll("#tc-pane [data-action='split']").forEach(node => {
      node.setAttribute('aria-pressed', on ? 'true' : 'false');
      node.textContent = (on ? '✓ ' : '') + node.textContent.replace(/^✓ /, '');  // a tick, like Spot/Perp
    });
    try { localStorage.setItem(SPLIT_STORE, on ? '1' : '0'); } catch (error) { /* ignore */ }
    if (on) { if (secondPane) secondPane.resume(); else secondPane = start('-2'); } else if (secondPane) secondPane.pause();
  }
  function start(PANE) {
  const root = document.getElementById('tc-pane' + PANE);
  if (!root) return null;
  const box = document.getElementById('tc-live-chart' + PANE);
  const legend = document.getElementById('tc-live-legend' + PANE);
  const status = document.getElementById('tc-live-status' + PANE);
  const dayBox = document.getElementById('tc-live-day' + PANE);  // only on /chart
  const overBox = document.getElementById('tc-live-overview' + PANE);  // only on /chart
  const layers = document.getElementById('tc-live-layers' + PANE);
  const STORE = 'tim-chart-layers-v1' + PANE + SPACE;
  const NAME_SHIFT = 20;  // candles a level's name sits inside its line (not centred on the line start)
  // Runde 4 (27.12.2026, 390 px phone): under 600 px the chart has no room for the long names. Measured on this
  // window's own chart box (not the screen, so a second chart counts too) and read afresh on every draw, so
  // turning the phone takes effect.
  const NARROW_PX = 600;
  // The font the library draws a marker's text in: layout.fontSize (12) and its standard family.
  const NAME_FONT = '12px -apple-system, BlinkMacSystemFont, \'Trebuchet MS\', Roboto, Ubuntu, sans-serif';
  const narrow = () => box.clientWidth < NARROW_PX;
  const STYLE = { solid: LWC.LineStyle.Solid, dotted: LWC.LineStyle.Dotted, dashed: LWC.LineStyle.Dashed };
  let symbol = (PANE ? root : host).dataset.symbol, timeframe = (PANE ? root : host).dataset.tf;
  let timer = null, model = null, first = true, request = 0, running = true;
  function markTabs() {
    root.querySelectorAll('a[data-tf]').forEach(node => {
      const on = node.dataset.tf === timeframe;
      node.classList.toggle('tc-tab--active', on);
      if (on) node.setAttribute('aria-current', 'page'); else node.removeAttribute('aria-current');
    });
    if (!PANE) {  // another coin is another page here: its link takes the timeframe along
      root.querySelectorAll('a[data-symbol]').forEach(node => {
        const missing = { NDX: ['3m', '6h', '12h', '3d'], USDTD: ['1m', '3m'] }[node.dataset.symbol];
        if (missing && missing.includes(timeframe)) return;  // no candles there: keep the link of the page
        const url = new URL(node.href); url.searchParams.set('tf', timeframe); node.href = url.pathname + url.search;
      });
      return;
    }
    root.querySelectorAll('a[data-symbol]').forEach(node => {
      const on = node.dataset.symbol === symbol;
      node.classList.toggle('tc-tab--active', on);
      if (on) node.setAttribute('aria-current', 'page'); else node.removeAttribute('aria-current');
    });
  }
  function rememberPane() {
    if (!PANE) return;
    try { localStorage.setItem(PANE2_STORE, JSON.stringify({ symbol, tf: timeframe })); } catch (error) { /* ignore */ }
  }
  if (PANE) {  // the second pane remembers its own coin and timeframe; only values the page offers count
    try {
      const saved = JSON.parse(localStorage.getItem(PANE2_STORE) || 'null') || {};
      if (root.querySelector(`a[data-symbol='${CSS.escape(String(saved.symbol))}']`)) symbol = saved.symbol;
      if (root.querySelector(`a[data-tf='${CSS.escape(String(saved.tf))}']`)) timeframe = saved.tf;
    } catch (error) { /* ignore */ }
    markTabs();
  }
  // Spot or perp trades behind volume profile, footprint, delta and bubbles (Beirat 29.10.2026, F5).
  const MARKET_STORE = 'tim-chart-market-v1' + PANE + SPACE;
  let market = (() => { try { return localStorage.getItem(MARKET_STORE) || 'spot'; } catch (error) { return 'spot'; } })();
  let lines = [];
  let flipTrail = [];  // one pale line through the earlier gamma flips (see drawFlipTrail)

  // The public view (src/dashboard/public_en.py) sets data-lang='en'; the Control Center stays German.
  const EN = host.dataset.lang === 'en';
  const LOCALE = EN ? 'en-US' : 'de-DE';
  // Times stay in UTC seconds on the axis (strictly ascending, also across the DST change); only the
  // labels show the viewer's local time, per point, so candles before and after the change both
  // carry the clock time Discord and TradingView show (a fixed offset put earlier candles one hour off).
  const local = t => t;
  const ZONE = { hour12: false };
  const TIME_FMT = new Intl.DateTimeFormat(LOCALE, { ...ZONE, hour: '2-digit', minute: '2-digit' });
  const DAY_FMT = new Intl.DateTimeFormat(LOCALE, { ...ZONE, day: '2-digit', month: '2-digit' });
  const MONTH_FMT = new Intl.DateTimeFormat(LOCALE, { ...ZONE, month: 'short', year: '2-digit' });
  const YEAR_FMT = new Intl.DateTimeFormat(LOCALE, { ...ZONE, year: 'numeric' });
  const FULL_FMT = new Intl.DateTimeFormat(LOCALE, { ...ZONE, weekday: 'short', day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' });
  const asDate = t => new Date(Number(t) * 1000);
  const tickLabel = (t, type) => {
    const d = asDate(t);
    if (type === 0) return YEAR_FMT.format(d);
    if (type === 1) return MONTH_FMT.format(d);
    if (type === 2) return DAY_FMT.format(d);
    return TIME_FMT.format(d);
  };
  const T = EN
    ? { slNow: 'SL now', running: ' running', periods: ' periods', price: 'Price', loading: 'Loading…', candles: 'candles', lastCandle: (at, min) => `last candle ${at}, ${min} min ago`, stale: 'data stale', asOf: 'as of', next: 'Next release', emaShort: n => `needs 200 candles (${n} so far)`, emaFixed: 'EMA 200: always on',
        failed: m => `Loading failed (${m}). Retrying in 30 s.` }
    : { slNow: 'SL jetzt', running: ' lfd.', periods: ' Perioden', price: 'Kurs', loading: 'Lade…', candles: 'Kerzen', lastCandle: (at, min) => `letzte Kerze ${at}, vor ${min} min`, stale: 'Daten veraltet', asOf: 'Stand', next: 'Nächster Termin', emaShort: n => `braucht 200 Kerzen (erst ${n} da)`, emaFixed: 'EMA 200: immer an',
        failed: m => `Laden fehlgeschlagen (${m}). Neuer Versuch in 30 s.` };
  const P = EN
    ? { cvdSpot: 'CVD spot', cvdPerp: 'CVD perp', delta: 'Delta volume', oi: 'OI Binance (BTC)', oiBybit: 'OI Bybit (BTC)', oiZ: 'OI Z 7.5d (Binance only)', funding: 'Funding % / 8h', premium: 'Coinbase premium %', domBtc: 'BTC.D %', domUsdt: 'USDT.D %',
        health: (ok, n, gaps) => `Perp check: ${ok}/${n} h equal to Binance, ${gaps} gaps` }
    : { cvdSpot: 'CVD Spot', cvdPerp: 'CVD Perp', delta: 'Delta Volume', oi: 'OI Binance (BTC)', oiBybit: 'OI Bybit (BTC)', oiZ: 'OI-Z 7,5 T (nur Binance)', funding: 'Funding % / 8 h', premium: 'Coinbase-Premium %', domBtc: 'BTC.D %', domUsdt: 'USDT.D %',
        health: (ok, n, gaps) => `Perp-Prüfung: ${ok}/${n} h gleich mit Binance, ${gaps} Lücken` };
  // The chart library calls this for every price label on every frame: toLocaleString with options builds a new
  // formatter each call (Uzi 10.11.2026 "chart zu langsam": ~90 % of the frame time on a phone), so build them once.
  const NUM_FMT = [4, 2, 1].map(digits => new Intl.NumberFormat(LOCALE, { maximumFractionDigits: digits }));
  const FMT_CACHE = new Map();  // the same prices come back every frame
  const fmt = v => {
    if (v == null) return '–';
    const n = Number(v);
    let text = FMT_CACHE.get(n);
    if (text === undefined) {
      if (FMT_CACHE.size > 5000) FMT_CACHE.clear();
      text = NUM_FMT[n < 10 ? 0 : n < 1000 ? 1 : 2].format(n);
      FMT_CACHE.set(n, text);
    }
    return text;
  };

  const chart = LWC.createChart(box, {
    autoSize: true,
    layout: { background: { type: 'solid', color: '#0b0f16' }, textColor: '#c3cad6', fontSize: 12, attributionLogo: false },
    grid: { vertLines: { color: 'rgba(120,134,156,0.10)' }, horzLines: { color: 'rgba(120,134,156,0.10)' } },
    crosshair: { mode: LWC.CrosshairMode.Normal },
    rightPriceScale: { borderColor: 'rgba(120,134,156,0.35)', scaleMargins: { top: 0.06, bottom: 0.18 } },
    timeScale: { borderColor: 'rgba(120,134,156,0.35)', timeVisible: true, secondsVisible: false, rightOffset: 8, tickMarkFormatter: tickLabel },
    localization: { locale: LOCALE, priceFormatter: fmt, timeFormatter: t => FULL_FMT.format(asDate(t)) },
    // Phone: one finger moves the chart freely (also up and down), dragging the price axis stretches it, two
    // fingers zoom (Uzi 22.11.2026: could neither zoom nor move it). Until then a vertical swipe scrolled the
    // page, which also blocked the price axis. The page still scrolls outside the chart; "Go to now" and
    // "Show all" switch the automatic price scale back on.
    handleScroll: { vertTouchDrag: true },
  });
  const autoPrice = () => chart.priceScale('right').applyOptions({ autoScale: true });
  // The library ignores an up/down drag while the price axis scales itself, so the chart only moved sideways.
  // A drag that starts mostly up or down switches the automatic price axis off first (like TradingView); a
  // sideways drag keeps it. Runs before the library sees the move: pointer events come before touch and mouse
  // events, and the library starts its drag at the same 5 px.
  let dragFrom = null;
  box.addEventListener('pointerdown', e => { dragFrom = e.isPrimary ? { x: e.clientX, y: e.clientY } : null; }, { capture: true, passive: true });
  box.addEventListener('pointermove', e => {
    if (!dragFrom || !e.isPrimary || !e.buttons) return;
    const dx = Math.abs(e.clientX - dragFrom.x), dy = Math.abs(e.clientY - dragFrom.y);
    if (dx + dy < 5) return;
    const onAxis = e.clientX - box.getBoundingClientRect().left > chart.timeScale().width();  // the axis has its own drag
    if (dy > dx && !onAxis && chart.priceScale('right').options().autoScale) chart.priceScale('right').applyOptions({ autoScale: false });
    dragFrom = null;
  }, { capture: true, passive: true });
  for (const name of ['pointerup', 'pointercancel']) box.addEventListener(name, () => { dragFrom = null; }, { capture: true, passive: true });
  const candles = chart.addCandlestickSeries({
    upColor: '#26a69a', downColor: '#ef5350', borderVisible: false, wickUpColor: '#26a69a', wickDownColor: '#ef5350',
    priceLineColor: '#c3cad6',
  });
  const volume = chart.addHistogramSeries({ priceScaleId: 'vol', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false });
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
  // EMA 200 of the shown candles (Uzi 27.12.2026: "200 ema linie in jedes Timeframe locked"): not a layer but part of the
  // chart like the volume, so no layout, "Untick all" or saved choice can switch it off. The running candle counts, as on TradingView.
  // BEGIN emaLine
  function emaLine(bars, length) {
    if (bars.length < length) return [];
    let value = bars.slice(0, length).reduce((sum, bar) => sum + bar.close, 0) / length;  // starts from the plain average
    const out = [{ time: bars[length - 1].time, value }];
    for (const bar of bars.slice(length)) {
      value += (bar.close - value) * 2 / (length + 1);
      out.push({ time: bar.time, value });
    }
    return out;
  }
  // END emaLine
  const EMA_LENGTH = 200, EMA_NAME_BARS = 30;  // the name sits this many candles left of the newest one
  const EMA_SCALE = 1.5;  // the price axis makes room for the line up to this factor; farther away only the top row names it
  let emaPoints = [], emaAtBar = null;  // emaAtBar: value at the candle under the mouse
  const emaSeries = chart.addLineSeries({
    color: '#ffffff', lineWidth: 2, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false,
    autoscaleInfoProvider: original => {
      const info = original(), range = info && info.priceRange, seen = chart.timeScale().getVisibleRange();
      if (!range || !seen || !model) return null;
      let low = Infinity, high = -Infinity;
      for (const c of model.candles) {
        if (c.time < seen.from || c.time > seen.to) continue;
        low = Math.min(low, c.low); high = Math.max(high, c.high);
      }
      const wide = Math.max(high, range.maxValue) - Math.min(low, range.minValue);
      return high > low && wide <= (high - low) * EMA_SCALE ? info : null;
    },
  });
  function drawEma() {
    emaPoints = emaLine(model.candles, EMA_LENGTH);
    emaSeries.setData(emaPoints.map(p => ({ time: local(p.time), value: p.value })));
    const at = emaPoints[Math.max(0, emaPoints.length - 1 - EMA_NAME_BARS)];
    emaSeries.setMarkers(at ? [{ time: local(at.time), position: at.value >= model.last ? 'aboveBar' : 'belowBar', color: '#ffffff', shape: 'circle', size: 0.4, text: 'EMA 200' }] : []);
  }
  function emaText(value) {
    if (value == null && emaPoints.length) value = emaPoints[emaPoints.length - 1].value;
    return ` · EMA 200 ${value == null ? T.emaShort(model.candles.length) : fmt(value)}`;
  }
  let drawnLines = [];
  const drawPageLines = list => {
    drawnLines.forEach(line => candles.removePriceLine(line));
    drawnLines = list.filter(line => Number.isFinite(line.price)).map(line => candles.createPriceLine({ price: line.price, color: line.color || '#c3cad6', lineWidth: line.width === 2 ? 2 : 1,
      lineStyle: line.dotted ? LWC.LineStyle.Dotted : line.dashed ? LWC.LineStyle.Dashed : LWC.LineStyle.Solid, axisLabelVisible: true, title: String(line.title || '').slice(0, 48) }));
  };
  if (!PANE) drawPageLines(pageLines(host.dataset.lines));

  // Indicator windows under the chart: CVD spot vs. perp (each on its own scale, perp volume is 8-12x spot),
  // delta, open interest with its 7.5-day Z-score, funding, premium, dominance. Lightweight Charts 4 has no
  // panes, so the windows live in a second chart below the first one (Uzi 10.11.2026: the lines across the
  // candles were annoying; with a zoomed price axis the old bands lay on top of the candles). Both charts share
  // the time axis: same time points, same visible range, same width of the price axis.
  const subBox = document.createElement('div');
  subBox.className = 'tc-live__sub';
  subBox.hidden = true;
  box.after(subBox);
  const SUB_ROW = 120;  // px per indicator window
  const sub = LWC.createChart(subBox, {
    autoSize: true,
    layout: { background: { type: 'solid', color: '#0b0f16' }, textColor: '#c3cad6', fontSize: 12, attributionLogo: false },
    grid: { vertLines: { color: 'rgba(120,134,156,0.10)' }, horzLines: { visible: false } },
    crosshair: { mode: LWC.CrosshairMode.Normal, horzLine: { visible: false, labelVisible: false } },
    rightPriceScale: { borderColor: 'rgba(120,134,156,0.35)' },
    timeScale: { visible: false, rightOffset: 8 },
    localization: { locale: LOCALE, timeFormatter: t => FULL_FMT.format(asDate(t)) },
    handleScroll: { vertTouchDrag: false },
  });
  // Carries every time point of the upper chart (candles and the empty ones ahead), so bar n is the same bar in both.
  const subGrid = sub.addLineSeries({ priceScaleId: 'grid', lineVisible: false, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false });
  let aheadTimes = [];
  function syncSubTimes() {
    subGrid.setData((model ? model.candles.map(c => ({ time: local(c.time), value: 0 })) : []).concat(aheadTimes.map(time => ({ time, value: 0 }))));
  }
  function alignSub() {
    if (subBox.hidden) return;
    const width = chart.priceScale('right').width();
    if (width) sub.priceScale('right').applyOptions({ minimumWidth: width });
    const range = chart.timeScale().getVisibleLogicalRange();
    if (range) sub.timeScale().setVisibleLogicalRange(range);
  }
  let subTouched = false;  // only a hand on the lower chart may move the upper one
  for (const name of ['pointerenter', 'pointerdown', 'touchstart']) subBox.addEventListener(name, () => { subTouched = true; }, { passive: true });
  for (const name of ['pointerleave', 'touchend', 'touchcancel']) subBox.addEventListener(name, () => { subTouched = false; }, { passive: true });
  chart.timeScale().subscribeVisibleLogicalRangeChange(range => { if (range && !subBox.hidden) sub.timeScale().setVisibleLogicalRange(range); });
  sub.timeScale().subscribeVisibleLogicalRangeChange(range => {  // dragging or zooming in the lower chart moves the upper one
    const upper = chart.timeScale().getVisibleLogicalRange();
    if (!subTouched) { if (upper && !subBox.hidden) sub.timeScale().setVisibleLogicalRange(upper); return; }  // new data must not move the upper chart
    if (range && !subBox.hidden && (!upper || Math.abs(upper.from - range.from) > 1e-6 || Math.abs(upper.to - range.to) > 1e-6)) chart.timeScale().setVisibleLogicalRange(range);
  });
  chart.subscribeCrosshairMove(param => {
    if (subBox.hidden) return;
    if (param && param.time) sub.setCrosshairPosition(0, param.time, subGrid); else sub.clearCrosshairPosition();
  });
  const band = { lastValueVisible: true, priceLineVisible: false, crosshairMarkerVisible: false };
  const cvdSpot = sub.addLineSeries({ ...band, priceScaleId: 'cvd_spot', color: '#5ec8d8', lineWidth: 2, title: P.cvdSpot, visible: false });
  const cvdPerp = sub.addLineSeries({ ...band, priceScaleId: 'cvd_perp', color: '#ffb020', lineWidth: 2, title: P.cvdPerp, visible: false });
  // Delta per candle of the chosen market (difference of the CVD line), with a line at ± the size 90 % of the
  // candles stay below: the candles that stick out are the ones worth a look (Uzi 09.11.2026).
  let deltaMarks = [], deltaEdge = 0;
  const deltaBars = sub.addHistogramSeries({
    ...band, priceScaleId: 'delta', title: P.delta, visible: false, priceFormat: { type: 'volume' },
    autoscaleInfoProvider: original => {  // the band always holds both threshold lines, also while only small candles are in view
      const info = original();
      if (info && info.priceRange && deltaEdge > 0) {
        info.priceRange.minValue = Math.min(info.priceRange.minValue, -deltaEdge * 1.15);
        info.priceRange.maxValue = Math.max(info.priceRange.maxValue, deltaEdge * 1.15);
      }
      return info;
    },
  });
  const oiZ = sub.addHistogramSeries({ ...band, priceScaleId: 'oi_z', title: P.oiZ, visible: false, priceFormat: { type: 'price', precision: 2, minMove: 0.01 } });
  const oiLine = sub.addLineSeries({ ...band, priceScaleId: 'oi', color: '#c3cad6', lineWidth: 1, title: P.oi, visible: false,
                                       priceFormat: { type: 'volume' } });
  // Second venue (issue #162): Bybit linear open interest on the same scale, so the two lines compare in BTC.
  const oiBybit = sub.addLineSeries({ ...band, priceScaleId: 'oi', color: '#f7a35c', lineWidth: 1, title: P.oiBybit, visible: false,
                                        priceFormat: { type: 'volume' } });
  // Funding (scaled to 8 h so symbols compare) and Coinbase premium (Coinbase USD vs. Binance USDT in USD), both start hidden.
  const fundingBars = sub.addHistogramSeries({ ...band, priceScaleId: 'funding', title: P.funding, visible: false,
                                                 priceFormat: { type: 'price', precision: 4, minMove: 0.0001 } });
  const premiumLine = sub.addBaselineSeries({ ...band, priceScaleId: 'premium', title: P.premium, visible: false, baseValue: { type: 'price', price: 0 },
                                               topLineColor: '#26a69a', topFillColor1: 'rgba(38,166,154,0.28)', topFillColor2: 'rgba(38,166,154,0.04)',
                                               bottomLineColor: '#ef5350', bottomFillColor1: 'rgba(239,83,80,0.04)', bottomFillColor2: 'rgba(239,83,80,0.28)',
                                               lineWidth: 1, priceFormat: { type: 'price', precision: 3, minMove: 0.001 } });
  // BTC and USDT dominance (daily, market-wide), each on its own scale in one band; starts hidden.
  const domBtc = sub.addLineSeries({ ...band, priceScaleId: 'dom_btc', color: '#f7931a', lineWidth: 2, title: P.domBtc, visible: false,
                                       priceFormat: { type: 'price', precision: 2, minMove: 0.01 } });
  const domUsdt = sub.addLineSeries({ ...band, priceScaleId: 'dom_usdt', color: '#26a17b', lineWidth: 2, title: P.domUsdt, visible: false,
                                        priceFormat: { type: 'price', precision: 2, minMove: 0.01 } });
  // Upcoming CPI/FOMC dates after the last candle: empty (whitespace) candles to the right keep the time
  // axis evenly spaced, an invisible line carries the markers at the last price.
  const ahead = chart.addLineSeries({ lineVisible: false, lastValueVisible: false, priceLineVisible: false,
                                      crosshairMarkerVisible: false, autoscaleInfoProvider: () => null });
  // Thin lines between the indicator windows of the lower chart.
  const subLines = {
    lines: 0,
    updateAllViews() {},
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return { draw(target) {
          target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
            ctx.fillStyle = 'rgba(120,134,156,0.35)';
            for (let i = 0; i < subLines.lines; i += 1) ctx.fillRect(0, Math.round(i * mediaSize.height / subLines.lines), mediaSize.width, 1);
          });
        } };
      },
    },
  };
  subGrid.attachPrimitive(subLines);
  const BAND_SCALES = { cvd: ['cvd_spot', 'cvd_perp'], delta: ['delta'], oi: ['oi', 'oi_z'], funding: ['funding'], premium: ['premium'], dominance: ['dom_btc', 'dom_usdt'] };
  const bandHasData = key => {
    if (key === 'delta') return deltaSource().length > 1;
    const part = model && model[key];
    if (!part) return false;
    return key === 'cvd' ? part.spot.length || part.perp.length : part.points.length;
  };
  // What is drawn, not what is chosen: without perp candles or trades the server shows spot.
  const candleMarket = () => (model && model.candle_market) || market;
  const deltaSource = () => {  // the drawn market's CVD line, never the other market's
    const cvd = model && model.cvd;
    if (!cvd) return [];
    return candleMarket() === 'perp' ? cvd.perp : cvd.spot;
  };
  function layoutBands(groups) {
    const shown = ['delta', 'cvd', 'oi', 'funding', 'premium', 'dominance'].filter(key => groups.has(key) && bandHasData(key));
    // One window of SUB_ROW px per shown indicator, stacked in the lower chart; the candles keep their full height.
    const opened = subBox.hidden && shown.length > 0;
    subBox.hidden = !shown.length;
    subBox.style.height = shown.length * SUB_ROW + 'px';
    const share = 1 / Math.max(1, shown.length);
    shown.forEach((key, index) => {
      const margins = { top: index * share + 0.12 * share, bottom: 1 - (index + 1) * share + 0.08 * share };
      for (const id of BAND_SCALES[key]) sub.priceScale(id).applyOptions({ scaleMargins: margins, visible: false });
    });
    subLines.lines = shown.length;
    // Data set while the lower chart was hidden stayed invisible until the next refresh: draw it again once it has a size.
    if (opened) setTimeout(() => { syncSubTimes(); drawBands(); alignSub(); }, 60);
    setTimeout(alignSub, 0); setTimeout(alignSub, 120);  // after the lower chart took its new size
    deltaBars.applyOptions({ visible: shown.includes('delta') });
    cvdSpot.applyOptions({ visible: shown.includes('cvd') });
    cvdPerp.applyOptions({ visible: shown.includes('cvd') });
    oiLine.applyOptions({ visible: shown.includes('oi') });
    oiBybit.applyOptions({ visible: shown.includes('oi') && oiBybit.data().length > 0 });
    oiZ.applyOptions({ visible: shown.includes('oi') });
    fundingBars.applyOptions({ visible: shown.includes('funding') });
    premiumLine.applyOptions({ visible: shown.includes('premium') });
    domBtc.applyOptions({ visible: shown.includes('dominance') });
    domUsdt.applyOptions({ visible: shown.includes('dominance') });
  }
  function drawBands() {
    const cvd = (model && model.cvd) || { spot: [], perp: [] };
    // Only candle times: an extra time point would shift the bars of the lower chart against the upper one.
    const known = new Set(model ? model.candles.map(c => c.time) : []);
    cvdSpot.setData(cvd.spot.filter(([t]) => known.has(t)).map(([t, v]) => ({ time: local(t), value: v })));
    cvdPerp.setData(cvd.perp.filter(([t]) => known.has(t)).map(([t, v]) => ({ time: local(t), value: v })));
    const source = deltaSource(), deltas = [];
    for (let i = 1; i < source.length; i += 1) deltas.push([source[i][0], source[i][1] - source[i - 1][1]]);
    deltaBars.setData(deltas.filter(([t]) => known.has(t)).map(([t, v]) => ({ time: local(t), value: v, color: v >= 0 ? 'rgba(91,124,250,0.9)' : 'rgba(244,122,106,0.9)' })));
    for (const mark of deltaMarks) deltaBars.removePriceLine(mark);
    deltaMarks = [];
    const sizes = deltas.map(([, v]) => Math.abs(v)).sort((a, b) => a - b);
    const edge = sizes.length >= 20 ? sizes[Math.floor(sizes.length * 0.9)] : 0;
    deltaEdge = edge;
    if (edge > 0) {
      for (const price of [edge, -edge]) {
        deltaMarks.push(deltaBars.createPriceLine({ price, color: '#e8ecf3', lineWidth: 1, lineStyle: LWC.LineStyle.Solid, axisLabelVisible: false, title: '' }));
      }
    }
    // Open interest is hourly: each candle takes the last hour that began at or before it.
    const oi = model && model.oi;
    // A value holds for its own ``span`` (hour, settlement, day). After that it is a gap; only the newest one may be a span late.
    const HOUR = 3600, at = (points, t, span) => {
      let i = -1;
      while (i + 1 < points.length && points[i + 1][0] <= t) i += 1;
      const next = points[i + 1];
      if (next && next[0] - t < 60) return next;  // stamped seconds after its hour, it still belongs to that hour
      if (i < 0) return null;
      const age = t - points[i][0];
      return age < span || (!next && age < 2 * span + 60) ? points[i] : null;
    };
    const oiPoints = [], zPoints = [], bybitPoints = [];
    const bybit = oi && oi.venues ? oi.venues.find(v => v.venue === 'bybit') : null;
    if (oi && model.candles.length) {
      for (const c of model.candles) {
        const p = at(oi.points, c.time, HOUR); if (p) oiPoints.push({ time: local(c.time), value: p[1] });
        if (bybit) { const b = at(bybit.points, c.time, HOUR); if (b) bybitPoints.push({ time: local(c.time), value: b[1] }); }
        const z = at(oi.z, c.time, HOUR);
        if (z) zPoints.push({ time: local(c.time), value: z[1], color: z[1] >= 2 ? 'rgba(255,107,61,0.85)' : z[1] <= -2 ? 'rgba(63,182,255,0.85)' : 'rgba(132,145,163,0.45)' });
      }
    }
    oiLine.setData(oiPoints);
    oiBybit.setData(bybitPoints);
    // The unit is the coin of the chart (ETH, SOL ...), not always BTC.
    const coin = model && model.symbol ? String(model.symbol).replace(/USDT$/, '') : 'BTC';
    oiLine.applyOptions({ title: P.oi.replace('(BTC)', `(${coin})`) });
    oiBybit.applyOptions({ title: P.oiBybit.replace('(BTC)', `(${coin})`) });
    oiZ.setData(zPoints);
    // Funding per settlement and the hourly premium: each candle takes the last value that began at or before it.
    const fundingPoints = [], premiumPoints = [];
    const fund = model && model.funding, prem = model && model.premium;
    const fundingSpan = ((fund && fund.interval_hours) || 8) * HOUR;
    if (model && model.candles.length) {
      for (const c of model.candles) {
        const f = fund && at(fund.points, c.time, fundingSpan);
        if (f) {
          const v = f[2];
          const color = v >= fund.high_8h ? 'rgba(255,107,61,0.85)' : v < 0 ? 'rgba(63,182,255,0.85)' : 'rgba(132,145,163,0.45)';
          fundingPoints.push({ time: local(c.time), value: v, color });
        }
        const p = prem && at(prem.points, c.time, HOUR);
        if (p) premiumPoints.push({ time: local(c.time), value: p[1] });
      }
    }
    fundingBars.setData(fundingPoints);
    premiumLine.setData(premiumPoints);
    // Dominance per day (placed at the next 00:00 UTC): each candle takes the last complete day.
    const dom = model && model.dominance, btcD = [], usdtD = [];
    if (dom && model.candles.length) {
      for (const c of model.candles) {
        const d = at(dom.points, c.time, 24 * HOUR);
        if (d) { btcD.push({ time: local(c.time), value: d[1] }); usdtD.push({ time: local(c.time), value: d[2] }); }
      }
    }
    domBtc.setData(btcD);
    domUsdt.setData(usdtD);
  }
  function showMarket() {
    const m = model && model.markets;
    root.querySelectorAll('[data-market]').forEach(node => {
      const key = node.dataset.market;
      const active = m ? m.active === key : market === key;
      // A tick instead of the tab colour: the page's button style would hide the active tab's text.
      node.textContent = (active ? '✓ ' : '') + (key === 'perp' ? 'Perp' : 'Spot');
      node.setAttribute('aria-pressed', active ? 'true' : 'false');
      node.disabled = !!m && !m.available.includes(key) && !active;
    });
  }

  // TPO profiles (Market Profile per day) drawn on the chart canvas behind the candles:
  // one row per price step, width = number of 30-minute periods that traded there,
  // value area brighter, POC marked, single prints in orange, letters when there is room.
  const tpo = {
    chart: null, series: null, requestUpdate: null, visible: true,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!tpo.visible || !tpo.chart || !model || !model.tpo || !model.tpo.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = tpo.chart.timeScale();
              const firstTime = local(model.candles[0].time);
              const leftEdge = scale.timeToCoordinate(firstTime);
              for (const day of model.tpo) {
                const start = local(Date.parse(day.start) / 1000);
                const end = local(Date.parse(day.end) / 1000);
                let x0 = scale.timeToCoordinate(start);
                if (x0 === null) { if (start < firstTime && leftEdge !== null) x0 = leftEdge; else continue; }
                let x1 = scale.timeToCoordinate(end);
                if (x1 === null) x1 = day.running ? scale.logicalToCoordinate(lastSlot()) : null;
                if (x1 === null) x1 = mediaSize.width;
                if (x1 < 0 || x0 > mediaSize.width) continue;
                x0 = Math.max(0, x0);  // a day that began left of the view keeps its profile at the left edge
                const span = Math.max(20, x1 - x0);
                const maxWidth = Math.min(span * 0.6, 160);
                const unit = maxWidth / Math.max(1, day.max_count);
                let anyLetters = false;
                for (const row of day.rows) {
                  const yTop = tpo.series.priceToCoordinate(row.price + day.step);
                  const yBottom = tpo.series.priceToCoordinate(row.price);
                  if (yTop === null || yBottom === null) continue;
                  const height = Math.max(1, yBottom - yTop - 1);
                  const width = Math.max(2, row.count * unit);
                  const inValue = row.price >= day.val && row.price < day.vah - day.step / 2;  // vah is the upper edge of the last row
                  ctx.fillStyle = row.price === day.poc ? 'rgba(245,197,66,0.70)' : row.single ? 'rgba(255,159,67,0.55)'
                    : inValue ? 'rgba(94,200,216,0.38)' : 'rgba(94,200,216,0.16)';
                  ctx.fillRect(x0 + 1, yTop + 0.5, width, height);
                  if (height >= 9 && unit >= 6.5) {
                    anyLetters = true;
                    ctx.fillStyle = 'rgba(230,236,245,0.85)';
                    ctx.font = '9px ui-monospace, Menlo, monospace';
                    ctx.textBaseline = 'middle';
                    ctx.fillText(row.letters, x0 + 2, yTop + height / 2 + 0.5, width - 2);
                  }
                }
                const yLabel = tpo.series.priceToCoordinate(day.high);
                if (yLabel !== null) {
                  ctx.fillStyle = 'rgba(94,200,216,0.95)';
                  ctx.font = '11px ui-monospace, Menlo, monospace';
                  ctx.textBaseline = 'bottom';
                  const name = `TPO ${day.label}${day.running ? T.running : ''} · POC ${fmt(day.poc)}${anyLetters ? '' : ' · ' + day.periods + T.periods}`;
                  // Uzi 11.12.2026 (zoomed out, every layer on): day names wider than their day lay over each other.
                  if (ctx.measureText(name).width + 4 <= x1 - x0) ctx.fillText(name, x0 + 2, Math.max(12, yLabel - 2));
                }
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(tpo);

  // Volume profile per day from TIM's own trades: bars from the day's right edge to the left,
  // width = volume per price step, value area brighter, POC yellow; delta per row as a thin mark.
  const vp = {
    chart: null, series: null, requestUpdate: null, visible: true,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!vp.visible || !vp.chart || !model || !model.volume_profile || !model.volume_profile.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = vp.chart.timeScale();
              for (const day of model.volume_profile) {
                const start = local(Date.parse(day.start) / 1000);
                const end = local(Date.parse(day.end) / 1000);
                let x0 = scale.timeToCoordinate(start);
                let x1 = scale.timeToCoordinate(end);
                if (x1 === null) x1 = day.running ? scale.logicalToCoordinate(lastSlot()) : null;
                if (x1 === null) x1 = mediaSize.width;
                if (x0 === null) x0 = 0;
                if (x1 < 0 || x0 > mediaSize.width) continue;
                x1 = Math.min(x1, mediaSize.width);
                const maxWidth = Math.min(Math.max(20, x1 - x0) * 0.35, 120);
                const unit = maxWidth / Math.max(1e-9, day.max_volume);
                for (const row of day.rows) {
                  const yTop = vp.series.priceToCoordinate(row.price + day.step);
                  const yBottom = vp.series.priceToCoordinate(row.price);
                  if (yTop === null || yBottom === null) continue;
                  const height = Math.max(1, yBottom - yTop - 1);
                  const width = Math.max(1, row.volume * unit);
                  const inValue = row.price >= day.val && row.price < day.vah - day.step / 2;  // vah is the upper edge of the last row
                  ctx.fillStyle = row.price === day.poc ? 'rgba(245,197,66,0.75)' : inValue ? 'rgba(76,141,255,0.42)' : 'rgba(76,141,255,0.18)';
                  ctx.fillRect(x1 - width - 1, yTop + 0.5, width, height);
                  ctx.fillStyle = row.delta >= 0 ? 'rgba(38,166,154,0.9)' : 'rgba(239,83,80,0.9)';
                  ctx.fillRect(x1 - 3, yTop + 0.5, 2, height);  // thin delta mark at the edge: green = more aggressive buying
                }
                // Name under the profile (the TPO name sits at the top of the next day, at the same x).
                const yLabel = vp.series.priceToCoordinate(day.rows[0].price);
                if (yLabel !== null) {
                  ctx.fillStyle = 'rgba(140,180,255,0.95)';
                  ctx.font = '11px ui-monospace, Menlo, monospace';
                  ctx.textBaseline = 'top';
                  ctx.textAlign = 'right';
                  const name = `VP ${day.label}${day.running ? T.running : ''} · POC ${fmt(day.poc)} · Δ ${day.delta >= 0 ? '+' : ''}${fmt(day.delta)}`;
                  if (ctx.measureText(name).width + 8 <= x1 - Math.max(0, x0)) ctx.fillText(name, x1 - 4, Math.min(mediaSize.height - 14, yLabel + 3));
                  ctx.textAlign = 'left';
                }
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(vp);

  // Estimated liquidation heatmap (src/liquidation_map): one band per price row from the period the
  // positions were opened until a candle traded through it (or to the right edge while still open).
  // Colour by size against the strongest cell, viridis like CoinGlass (Uzi 15.12.2026): dark purple (small), teal, green,
  // yellow (large). Swept bands stay fainter. An estimate, not orders.
  const VIRIDIS = [[68, 1, 84], [59, 82, 139], [33, 145, 140], [94, 201, 98], [253, 231, 37]];
  function heatColor(share, open) {
    const s = Math.max(0, Math.min(1, share)) * (VIRIDIS.length - 1);
    const i = Math.min(VIRIDIS.length - 2, Math.floor(s)), f = s - i;
    const [r, g, b] = VIRIDIS[i].map((v, k) => Math.round(v + (VIRIDIS[i + 1][k] - v) * f));
    const alpha = (open ? 0.30 : 0.12) + (open ? 0.55 : 0.25) * (s / (VIRIDIS.length - 1));
    return `rgba(${r},${g},${b},${alpha.toFixed(3)})`;
  }
  const liq = {
    chart: null, series: null, requestUpdate: null, visible: true,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            const heat = model && model.liquidation;
            if (!liq.visible || !liq.chart || !heat || !heat.cells || !heat.cells.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = liq.chart.timeScale();
              const firstTime = local(model.candles[0].time);
              const right = scale.logicalToCoordinate(lastSlot() + 8);
              const max = Math.max(1, heat.max_usd);
              for (const cell of heat.cells) {
                const start = local(cell.start), end = cell.end == null ? null : local(cell.end);
                let x0 = start < firstTime ? 0 : scale.timeToCoordinate(start);
                let x1 = end == null ? (right === null ? mediaSize.width : right) : scale.timeToCoordinate(end);
                if (x0 === null || x1 === null || x1 < 0 || x0 > mediaSize.width) continue;
                const yTop = liq.series.priceToCoordinate(cell.price + heat.step);
                const yBottom = liq.series.priceToCoordinate(cell.price);
                if (yTop === null || yBottom === null) continue;
                ctx.fillStyle = heatColor(cell.usd / max, cell.end == null);
                ctx.fillRect(Math.max(0, x0), yTop, Math.max(1, Math.min(mediaSize.width, x1) - Math.max(0, x0)), Math.max(1, yBottom - yTop));
              }
              // Say on the chart itself that this is an estimate and how well it met real liquidations (Uzi 07.12.2026).
              const cal = heat.calibration;
              if (cal) {
                const text = EN ? cal.text_en : cal.text;
                ctx.font = '500 9px ui-sans-serif, system-ui, sans-serif'; ctx.textBaseline = 'middle'; ctx.textAlign = 'left';
                const w = ctx.measureText(text).width + 8;
                ctx.fillStyle = 'rgba(11,15,22,0.75)'; ctx.fillRect(4, mediaSize.height - 15, w, 13);
                ctx.fillStyle = 'rgba(230,181,106,0.9)'; ctx.fillText(text, 8, mediaSize.height - 8);
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(liq);

  // Fibonacci retracement of the newest swing leg (src/dashboard/chart_live.fib_retracement), drawn like
  // TradingView's Fib tool: dashed line from the swing start to its end, coloured zones between the levels
  // from the swing start to the newest candle, level and price on the left. Display only, not a signal.
  const FIB_COLORS = { '0': '#787b86', '0.236': '#f23645', '0.382': '#ff9800', '0.5': '#4caf50', '0.618': '#089981',
                       '0.786': '#00bcd4', '0.886': '#9575cd', '0.941': '#ba68c8', '1': '#787b86', '1.618': '#2962ff' };
  const fibColor = ratio => FIB_COLORS[String(ratio)] || '#c9a227';
  const alpha = (hex, a) => `rgba(${parseInt(hex.slice(1, 3), 16)},${parseInt(hex.slice(3, 5), 16)},${parseInt(hex.slice(5, 7), 16)},${a})`;
  const fib = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            const leg = model && model.fib;
            if (!fib.visible || !fib.chart || !leg || !leg.levels || !leg.levels.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = fib.chart.timeScale();
              let x0 = scale.timeToCoordinate(local(leg.start));
              const xEnd = scale.timeToCoordinate(local(leg.end));
              const x1 = scale.logicalToCoordinate(lastSlot() + 3);
              if (x0 === null) x0 = local(leg.start) < local(model.candles[0].time) ? 0 : null;
              if (x0 === null || x1 === null || x1 < 0 || x0 > mediaSize.width) return;
              const left = Math.max(0, x0), right = Math.min(mediaSize.width, x1);
              const levels = [...leg.levels].sort((a, b) => a.ratio - b.ratio);
              const ys = levels.map(level => fib.series.priceToCoordinate(level.price));
              for (let i = 0; i + 1 < levels.length; i++) {  // zone between two levels in the colour of the outer one
                if (ys[i] === null || ys[i + 1] === null) continue;
                ctx.fillStyle = alpha(fibColor(levels[i + 1].ratio), 0.12);
                ctx.fillRect(left, Math.min(ys[i], ys[i + 1]), right - left, Math.abs(ys[i + 1] - ys[i]));
              }
              ctx.font = '11px ui-monospace, Menlo, monospace';
              ctx.textBaseline = 'middle';
              const inside = x0 < 130;  // no room left of the swing: labels go inside the zones
              ctx.textAlign = inside ? 'left' : 'right';
              levels.forEach((level, i) => {
                const y = ys[i];
                if (y === null) return;
                const color = fibColor(level.ratio);
                ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.setLineDash([]);
                ctx.beginPath(); ctx.moveTo(left, Math.round(y) + 0.5); ctx.lineTo(right, Math.round(y) + 0.5); ctx.stroke();
                ctx.fillStyle = color;
                const text = `${level.ratio} (${fmt(level.price)})` + (level.ratio === 0 ? ` · ${narrow() ? '' : leg.market ? `${leg.market} ` : ''}Fib ${leg.tf}` : '');
                ctx.fillText(text, inside ? left + 4 : left - 6, inside ? y - 7 : y);
              });
              // the swing itself: from its start (level 1) to its end (level 0)
              const yA = fib.series.priceToCoordinate(leg.start_price), yB = fib.series.priceToCoordinate(leg.end_price);
              if (yA !== null && yB !== null && xEnd !== null) {
                ctx.strokeStyle = 'rgba(195,202,214,0.75)'; ctx.lineWidth = 1; ctx.setLineDash([5, 4]);
                ctx.beginPath(); ctx.moveTo(x0, yA); ctx.lineTo(xEnd, yB); ctx.stroke();
                ctx.setLineDash([]);
              }
              ctx.textAlign = 'left';
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(fib);

  // Footprint like TradingView's: rows follow the zoom (finer price steps the closer you get).
  // Far out: a short hint. Medium zoom: one heat column per candle (colour = delta, strength = volume).
  // Close: bid × ask numbers per row next to a slim candle, POC framed, 4:1 imbalances coloured,
  // stacked imbalances (3+) as a bar at the side, unfinished auctions dotted, Δ and volume under the candle.
  const FP = { heatWidth: 8, numberWidth: 40, numberRow: 13, heatRow: 3, ratio: 4, stack: 3, merges: [1, 2, 4, 5, 10, 20, 25, 50, 100, 200] };
  const FP_TEXT = EN
    ? { zoom: 'Footprint: zoom in (or the “Footprint” button)', vol: 'V' }
    : { zoom: 'Footprint: hineinzoomen (oder Knopf „Footprint“)', vol: 'V' };
  // Rows of one bar at ``k`` times the sent step: sums per row, imbalances and stacks for that row size.
  function fpRows(bar, step, k) {
    const size = step * k;
    const cells = new Map();
    for (const [price, bid, ask] of bar.levels) {
      const index = Math.floor(price / size + 1e-9);
      const cell = cells.get(index) || { index, price: index * size, bid: 0, ask: 0 };
      cell.bid += bid; cell.ask += ask;
      cells.set(index, cell);
    }
    const rows = [...cells.values()].sort((a, b) => a.index - b.index);
    let poc = rows[0];
    for (const row of rows) {
      if (row.bid + row.ask > poc.bid + poc.ask) poc = row;
    }
    const lowest = rows[0].index, highest = rows[rows.length - 1].index;
    rows.forEach(row => {
      // Same rule as the server and orderflow_scenario.footprint (F1): diagonal, one row away; an empty row
      // in between counts as zero (Prüfung 31.10.2026: before, a gap hid the imbalance here and the server
      // compared with a row two steps away).
      const below = cells.get(row.index - 1) || { bid: 0, ask: 0 }, above = cells.get(row.index + 1) || { bid: 0, ask: 0 };
      row.askImb = row.index > lowest && row.ask > 0 && row.ask >= FP.ratio * below.bid;
      row.bidImb = row.index < highest && row.bid > 0 && row.bid >= FP.ratio * above.ask;
      row.poc = row === poc;
    });
    const stacks = [];
    for (const side of ['ask', 'bid']) {
      let run = [];
      for (const row of rows.concat([null])) {
        const marked = row && (side === 'ask' ? row.askImb : row.bidImb);
        if (marked && (!run.length || run[run.length - 1].index === row.index - 1)) { run.push(row); continue; }
        if (run.length >= FP.stack) stacks.push({ side, low: run[0].price, high: run[run.length - 1].price + size });
        run = marked ? [row] : [];
      }
    }
    return { size, rows, stacks };
  }
  // Two ways to draw the footprint. 'delta' (Uzi 09.11.2026: "die perfekte Footprint-Darstellung"):
  // a slim candle and, per price row, one bar to the right, long = much delta, blue =
  // more market buys, red = more market sells. 'cells': heat columns and bid × ask numbers as before.
  // 'profile' (Uzi 10.11.2026, "Footprint profile"): the same slim candle, but each bar is the volume
  // traded at that price (a small volume profile per candle), red part = market sells, blue = market buys.
  const FP_STYLES = ['cells', 'delta', 'profile'];
  const FP_STYLE = 'tim-chart-fp-style-v1' + PANE + SPACE;
  let fpStyle = (() => { try { const saved = localStorage.getItem(FP_STYLE); return FP_STYLES.includes(saved) ? saved : FP_STYLES.includes(host.dataset.fp) ? host.dataset.fp : 'cells'; } catch (error) { return 'cells'; } })();
  function setFpStyle(style) {
    fpStyle = FP_STYLES.includes(style) ? style : 'cells';
    try { localStorage.setItem(FP_STYLE, fpStyle); } catch (error) { /* ignore */ }
    if (fp.requestUpdate) fp.requestUpdate();
  }
  function drawDeltaBars(ctx, mediaSize, scale, step, barWidth, perStep) {
    const k = FP.merges.find(m => m * perStep >= 4) || FP.merges[FP.merges.length - 1];
    const half = Math.max(3, Math.min(barWidth * 0.46, 60));
    for (const bar of model.footprint.bars) {
      const x = scale.timeToCoordinate(local(bar.time));
      if (x === null || x < -barWidth || x > mediaSize.width + barWidth) continue;
      const { size, rows } = fpRows(bar, step, k);
      const profile = fpStyle === 'profile';
      const maxDelta = Math.max(...rows.map(r => Math.abs(r.ask - r.bid)), 1e-12);
      const maxVolume = Math.max(...rows.map(r => r.ask + r.bid), 1e-12);
      const candle = fp.byTime.get(bar.time);
      const up = candle ? candle.close >= candle.open : bar.delta >= 0;
      const left = x - half, room = 2 * half - 5;
      const yTopAll = fp.series.priceToCoordinate(Math.max(rows[rows.length - 1].price + size, candle ? candle.high : -Infinity));
      const yBottomAll = fp.series.priceToCoordinate(Math.min(rows[0].price, candle ? candle.low : Infinity));
      if (yTopAll === null || yBottomAll === null) continue;
      ctx.fillStyle = 'rgba(11,15,22,1)';  // hides the library's wide candle behind the slim one
      ctx.fillRect(left - 1, yTopAll - 1, 2 * half + 2, yBottomAll - yTopAll + 2);
      if (candle) {
        const yH = fp.series.priceToCoordinate(candle.high), yL = fp.series.priceToCoordinate(candle.low);
        const yO = fp.series.priceToCoordinate(candle.open), yC = fp.series.priceToCoordinate(candle.close);
        if (yH !== null && yL !== null && yO !== null && yC !== null) {
          ctx.fillStyle = up ? '#5b7cfa' : '#f47a6a';
          ctx.fillRect(left + 1, yH, 1, yL - yH);
          ctx.fillRect(left, Math.min(yO, yC), 3, Math.max(1, Math.abs(yC - yO)));
        }
      }
      for (const row of rows) {
        const yTop = fp.series.priceToCoordinate(row.price + size), yBottom = fp.series.priceToCoordinate(row.price);
        if (yTop === null || yBottom === null) continue;
        const delta = row.ask - row.bid;
        const height = Math.max(1, yBottom - yTop - (yBottom - yTop > 3 ? 1 : 0));
        if (profile) {  // length = volume at this price; sells (hit the bid) first, buys (lifted the ask) after
          const total = row.ask + row.bid;
          const width = Math.max(1, room * total / maxVolume);
          const sells = total > 0 ? width * row.bid / total : 0;
          const alpha = row.poc ? 1 : 0.7;
          ctx.fillStyle = `rgba(244,122,106,${alpha})`;
          ctx.fillRect(left + 5, yTop, sells, height);
          ctx.fillStyle = `rgba(91,124,250,${alpha})`;
          ctx.fillRect(left + 5 + sells, yTop, width - sells, height);
        } else {
          const share = Math.abs(delta) / maxDelta;
          ctx.fillStyle = `rgba(${delta >= 0 ? '91,124,250' : '244,122,106'},${(0.35 + 0.65 * share).toFixed(3)})`;
          ctx.fillRect(left + 5, yTop, Math.max(1, room * share), height);
        }
        if (row.poc && barWidth >= 14) {  // most traded row: dotted line across the bar
          ctx.strokeStyle = 'rgba(195,202,214,0.7)'; ctx.lineWidth = 1; ctx.setLineDash([2, 2]);
          ctx.beginPath(); ctx.moveTo(left + 5, yTop + height / 2); ctx.lineTo(left + 5 + room, yTop + height / 2); ctx.stroke();
          ctx.setLineDash([]);
        }
      }
    }
  }
  const fp = {
    chart: null, series: null, requestUpdate: null, visible: true, byTime: new Map(),
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            if (!fp.visible || !fp.chart || !model || !model.footprint || !model.footprint.bars.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = fp.chart.timeScale();
              const step = model.footprint.step;
              const range = scale.getVisibleLogicalRange();
              if (!range || !step) return;
              const barWidth = mediaSize.width / Math.max(1, range.to - range.from);
              ctx.textBaseline = 'middle';
              if (barWidth < FP.heatWidth) {
                ctx.font = '11px ui-sans-serif, system-ui, sans-serif';
                ctx.textAlign = 'center';
                ctx.fillStyle = 'rgba(195,202,214,0.75)';
                ctx.fillText(FP_TEXT.zoom, mediaSize.width / 2, 14);
                ctx.textAlign = 'left';
                return;
              }
              const y0 = fp.series.priceToCoordinate(model.last || model.footprint.bars[model.footprint.bars.length - 1].poc);
              const y1 = fp.series.priceToCoordinate((model.last || model.footprint.bars[model.footprint.bars.length - 1].poc) + step);
              if (y0 === null || y1 === null) return;
              const perStep = Math.max(1e-6, Math.abs(y0 - y1));
              if (fpStyle !== 'cells') { drawDeltaBars(ctx, mediaSize, scale, step, barWidth, perStep); return; }
              const pick = need => FP.merges.find(k => k * perStep >= need) || FP.merges[FP.merges.length - 1];
              const numbers = barWidth >= FP.numberWidth;
              const k = pick(numbers ? FP.numberRow : FP.heatRow);
              const half = numbers ? Math.min(barWidth / 2 - 2, 70) : Math.max(2, Math.min(barWidth * 0.42, 30));
              const short = v => v >= 1000 ? (v / 1000).toFixed(1) + 'k' : v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v >= 1 ? v.toFixed(2) : v > 0 ? v.toFixed(3).replace(/^0/, '') : '0';
              for (const bar of model.footprint.bars) {
                const x = scale.timeToCoordinate(local(bar.time));
                if (x === null || x < -barWidth || x > mediaSize.width + barWidth) continue;
                const { size, rows, stacks } = fpRows(bar, step, k);
                const maxVolume = Math.max(...rows.map(r => r.bid + r.ask), 1e-12);
                const maxDelta = Math.max(...rows.map(r => Math.abs(r.ask - r.bid)), 1e-12);
                const candle = fp.byTime.get(bar.time);
                const left = numbers ? x - half + 6 : x - half;  // numbers: a slim candle sits in the first 5 px
                const width = x + half - left;
                const mid = left + width / 2;
                const fontSize = Math.max(8, Math.min(11, Math.floor(k * perStep) - 3));
                ctx.font = `${fontSize}px ui-monospace, Menlo, monospace`;
                let bottomY = -Infinity, topY = Infinity;
                if (numbers) {  // one dark backdrop over the whole bar, so the candle body never shows through empty rows
                  const yAllTop = fp.series.priceToCoordinate(rows[rows.length - 1].price + size), yAllBottom = fp.series.priceToCoordinate(rows[0].price);
                  if (yAllTop !== null && yAllBottom !== null) { ctx.fillStyle = 'rgba(11,15,22,0.96)'; ctx.fillRect(left - 1, yAllTop, width + 2, yAllBottom - yAllTop); }
                }
                for (const row of rows) {
                  const yTop = fp.series.priceToCoordinate(row.price + size);
                  const yBottom = fp.series.priceToCoordinate(row.price);
                  if (yTop === null || yBottom === null) continue;
                  const height = Math.max(1, yBottom - yTop);
                  bottomY = Math.max(bottomY, yBottom); topY = Math.min(topY, yTop);
                  const delta = row.ask - row.bid;
                  const shade = delta >= 0 ? '38,166,154' : '239,83,80';
                  if (numbers) {
                    ctx.fillStyle = 'rgba(11,15,22,0.94)';
                    ctx.fillRect(left, yTop, width, height - 1);
                    ctx.fillStyle = `rgba(${shade},${(0.10 + 0.45 * Math.abs(delta) / maxDelta).toFixed(3)})`;
                    ctx.fillRect(left, yTop, width, height - 1);
                    ctx.fillStyle = 'rgba(120,134,156,0.35)';
                    ctx.fillRect(mid, yTop, 1, height - 1);
                    ctx.textAlign = 'right';
                    ctx.font = `${row.bidImb ? 'bold ' : ''}${fontSize}px ui-monospace, Menlo, monospace`;
                    ctx.fillStyle = row.bidImb ? '#ff6b6b' : 'rgba(235,190,190,0.95)';
                    ctx.fillText(short(row.bid), mid - 3, yTop + height / 2, width / 2 - 4);
                    ctx.textAlign = 'left';
                    ctx.font = `${row.askImb ? 'bold ' : ''}${fontSize}px ui-monospace, Menlo, monospace`;
                    ctx.fillStyle = row.askImb ? '#3ee6c4' : 'rgba(185,235,220,0.95)';
                    ctx.fillText(short(row.ask), mid + 4, yTop + height / 2, width / 2 - 4);
                  } else {
                    ctx.fillStyle = `rgba(${shade},${(0.18 + 0.72 * (row.bid + row.ask) / maxVolume).toFixed(3)})`;
                    ctx.fillRect(left, yTop, width, Math.max(1, height - (height > 4 ? 1 : 0)));
                  }
                  if (row.poc) {
                    ctx.strokeStyle = '#f5c542'; ctx.lineWidth = 1;
                    // Snap both edges so a one-pixel frame stays sharp at fractional zoom.
                    const frameX = Math.round(left), frameY = Math.round(yTop);
                    const frameW = Math.max(1, Math.round(left + width) - frameX - 1);
                    const frameH = Math.max(1, Math.round(yTop + height) - frameY - 2);
                    ctx.strokeRect(frameX + 0.5, frameY + 0.5, frameW, frameH);
                  }
                }
                if (topY === Infinity) continue;
                for (const s of stacks) {  // stacked imbalances: bar at the side the aggressor pushed from
                  const yHigh = fp.series.priceToCoordinate(s.high), yLow = fp.series.priceToCoordinate(s.low);
                  if (yHigh === null || yLow === null) continue;
                  ctx.fillStyle = s.side === 'ask' ? '#3ee6c4' : '#ff6b6b';
                  ctx.fillRect(s.side === 'ask' ? x + half + 1 : left - 3, yHigh, 2, yLow - yHigh);
                }
                ctx.strokeStyle = '#ffa726'; ctx.lineWidth = 1; ctx.setLineDash([2, 2]);
                if (bar.unfinished_high) { ctx.beginPath(); ctx.moveTo(left, topY - 1.5); ctx.lineTo(left + width, topY - 1.5); ctx.stroke(); }
                if (bar.unfinished_low) { ctx.beginPath(); ctx.moveTo(left, bottomY + 1.5); ctx.lineTo(left + width, bottomY + 1.5); ctx.stroke(); }
                ctx.setLineDash([]);
                if (barWidth >= 24) {  // wide enough: name the orange dotted edge, it is no entry signal (Uzi 19.12.2026)
                  const word = EN ? 'unfinished' : 'unfertig';
                  ctx.save(); ctx.fillStyle = '#ffa726'; ctx.font = '9px ui-monospace, Menlo, monospace'; ctx.textAlign = 'left';
                  if (bar.unfinished_high) ctx.fillText(word, left + 2, topY - 4);
                  if (bar.unfinished_low) ctx.fillText(word, left + 2, bottomY + 11);
                  ctx.restore();
                }
                if (numbers && candle) {  // slim candle left of the cells
                  const yH = fp.series.priceToCoordinate(candle.high), yL = fp.series.priceToCoordinate(candle.low);
                  const yO = fp.series.priceToCoordinate(candle.open), yC = fp.series.priceToCoordinate(candle.close);
                  if (yH !== null && yL !== null && yO !== null && yC !== null) {
                    ctx.fillStyle = candle.close >= candle.open ? '#26a69a' : '#ef5350';
                    ctx.fillRect(x - half + 1.5, yH, 1, yL - yH);
                    ctx.fillRect(x - half, Math.min(yO, yC), 4, Math.max(1, Math.abs(yC - yO)));
                  }
                }
                if (barWidth >= 26) {  // Δ and volume under the candle
                  ctx.font = `${barWidth >= 60 ? 10 : 9}px ui-monospace, Menlo, monospace`;
                  ctx.textAlign = 'center';
                  ctx.fillStyle = bar.delta >= 0 ? 'rgba(38,166,154,1)' : 'rgba(239,83,80,1)';
                  ctx.fillText(`Δ ${bar.delta >= 0 ? '+' : '-'}${short(Math.abs(bar.delta))}`, x, bottomY + 9, 2 * half + 4);
                  if (numbers) {
                    ctx.fillStyle = 'rgba(195,202,214,0.85)';
                    ctx.fillText(`${FP_TEXT.vol} ${short(bar.total)}`, x, bottomY + 20, 2 * half + 4);
                  }
                }
              }
              ctx.textAlign = 'left';
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(fp);

  // Volume bubbles: large market orders from TIM's trades (one taker order = aggTrades of the same
  // millisecond and side). Circle at the order's time inside its candle and its average price; area
  // follows the order size against the largest in view; green = aggressive buyer, red = aggressive seller.
  // Absorbed (Uzi 09.11.2026: the bubbles were too large and did not show absorption): the candle closed
  // against the order (a big buy, close below its price; a big sell, close above). Those get a white ring,
  // the others stay faint. Only finished candles are judged; it is a reading of the candle, not a proof.
  const BUBBLE = { minR: 2, maxR: 11, labelR: 9, pxPer: 14, minCount: 20 };
  const absorbed = item => {
    const candle = fp.byTime.get(item.bar);
    if (!candle || !model || candle.time === model.candles[model.candles.length - 1].time) return false;
    return item.side > 0 ? candle.close < item.price : candle.close > item.price;
  };
  const bubbles = {
    chart: null, series: null, requestUpdate: null, visible: true, exo: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            const data = model && model.bubbles;
            if (!bubbles.visible || !bubbles.chart || !data || !data.items || !data.items.length || model.candles.length < 2) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = bubbles.chart.timeScale();
              const range = scale.getVisibleLogicalRange();
              if (!range) return;
              const barWidth = mediaSize.width / Math.max(1, range.to - range.from);
              const n = model.candles.length;
              const seconds = Math.max(1, model.candles[n - 1].time - model.candles[n - 2].time);
              // Only the largest orders in view (about one per 14 px of width), sized against the largest of them:
              // zoomed out the big ones stand out, zoomed in the smaller ones appear.
              const placed = [];
              for (const item of data.items) {
                const center = scale.timeToCoordinate(local(item.bar));
                const y = bubbles.series.priceToCoordinate(item.price);
                if (center === null || y === null) continue;
                const x = center + ((item.time - item.bar) / seconds - 0.5) * barWidth;
                if (x < -BUBBLE.maxR || x > mediaSize.width + BUBBLE.maxR) continue;
                placed.push({ item, x, y });
              }
              placed.sort((a, b) => b.item.usd - a.item.usd);  // biggest first, small ones drawn on top stay visible
              // Exo style (PDF "Market Order Bubbles", Leviathan): medium (x3) and large (x4.5) are multiples of a reference order.
              // TIM keeps only orders above a floor (floor_usd), so the true average order is unknown; the floor is the reference.
              // (Before, the reference was the mean of the kept big orders: only ~5 of 400 passed x3 and the layer looked empty, 18.11.2026.)
              const ref = Math.max(1, data.floor_usd || 100000);
              const cap = Math.max(BUBBLE.minCount, Math.round(mediaSize.width / BUBBLE.pxPer));
              const order = bubbles.exo ? placed.filter(p => p.item.usd >= EXO.bubbles.medium * ref).slice(0, cap)
                : placed.slice(0, cap);
              if (!order.length) return;
              const max = Math.max(1, order[0].item.usd);
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.font = '10px ui-sans-serif, system-ui, sans-serif';
              const texts = [];  // number boxes already drawn: a number that would cover one is left out (Uzi 11.11.2026)
              for (const { item, x, y } of order) {
                const multiple = item.usd / (bubbles.exo ? ref : 1);
                const large = item.usd / ref >= EXO.bubbles.large;
                const r = bubbles.exo ? Math.max(large ? 7 : 5, BUBBLE.maxR * Math.sqrt(item.usd / max))
                  : Math.max(BUBBLE.minR, BUBBLE.maxR * Math.sqrt(item.usd / max));
                const buy = item.side > 0;
                ctx.beginPath();
                ctx.arc(x, y, r, 0, Math.PI * 2);
                const bybit = item.venue === 'bybit';  // second venue (issue #162): hollow, dashed ring
                const held = bubbles.exo ? item.usd >= 0.4 * max : absorbed(item);
                ctx.fillStyle = bybit ? 'rgba(11,15,22,0.35)' : buy ? `rgba(38,200,140,${held ? 0.55 : 0.18})` : `rgba(239,83,80,${held ? 0.55 : 0.18})`;
                ctx.fill();
                ctx.lineWidth = 1;
                ctx.setLineDash(bybit ? [3, 2] : []);
                ctx.strokeStyle = buy ? `rgba(38,220,150,${held ? 0.95 : 0.55})` : `rgba(255,92,88,${held ? 0.95 : 0.55})`;
                ctx.stroke();
                ctx.setLineDash([]);
                if (held && !bubbles.exo) {  // white ring: the market took this order and closed against it
                  ctx.beginPath(); ctx.arc(x, y, r + 2, 0, Math.PI * 2);
                  ctx.lineWidth = 1.5; ctx.strokeStyle = 'rgba(232,236,243,0.95)'; ctx.stroke();
                }
                if (r >= BUBBLE.labelR) {
                  const text = item.quantity >= 100 ? item.quantity.toFixed(0) : item.quantity.toFixed(1);
                  const w = ctx.measureText(text).width + 2, h = 11;
                  const box = { x: x - w / 2, y: y - h / 2, w, h };
                  if (!texts.some(b => box.x < b.x + b.w && b.x < box.x + box.w && box.y < b.y + b.h && b.y < box.y + box.h)) {
                    texts.push(box);
                    ctx.fillStyle = '#e8edf5';
                    ctx.fillText(text, x, y);
                  }
                }
              }
              ctx.textAlign = 'left';
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(bubbles);

  // Big order zones and the live order book (Uzi 06.12.2026, after an orderflow reel: "genau so ein Chart").
  // Tape: large market orders that hit the same price row more than twice, as one bar from the first to the last hit,
  // label "count× | buy share". Depth: the resting limit orders of the public Binance book beside the price scale,
  // red sell orders above the price, green buy orders below, bar length = size against the largest row; refreshed
  // every 5 s while the layer is on (/api/chart/depth, src/dashboard/depth_profile.py). Display only, no signal.
  // Rows follow the view (Uzi 06.12.2026 on 15m: too few zones): about 1/100 of the price span of the last 200 candles.
  const TAPE = { rowsPerSpan: 100, spanCandles: 200, minHits: 3, max: 10, minWidth: 48, height: 12 };
  const niceStep = raw => {
    const power = Math.pow(10, Math.floor(Math.log10(raw)));
    for (const nice of [1, 2, 5, 10]) if (nice * power >= raw) return nice * power;
    return 10 * power;
  };
  const shortQty = q => q >= 1000 ? (q / 1000).toFixed(1) + 'K' : q >= 100 ? q.toFixed(0) : q >= 10 ? q.toFixed(1) : q.toFixed(2);
  const TAPE_T = EN ? { buys: 'big buys', sells: 'big sells', mixed: 'big orders, mixed', sellersAbs: 'sellers absorbed', buyersAbs: 'buyers absorbed', broken: 'later broken' }
    : { buys: 'große Käufe', sells: 'große Verkäufe', mixed: 'große Orders, gemischt', sellersAbs: 'Verkäufer aufgesaugt', buyersAbs: 'Käufer aufgesaugt', broken: 'später durchbrochen' };
  // BEGIN tapeVerdict (absorb-zone/1, Uzi 09.12.2026 "go bubble": 491 BTC of big orders near 49,380 on 1m held, then up)
  // Absorption verdict of a big order zone, display only. Sellers absorbed: at least 40 % of the zone's big orders were
  // sells, and from the candle of the LAST big sell on no finished candle closed more than one row below the zone,
  // until a finished candle closed at least reachRows rows above it, within `within` candles. Buyers absorbed: the mirror.
  // The verdict needs that reaction candle to be closed (before it, the zone stays unjudged: no look-ahead), and a later
  // close beyond the zone against the absorbers marks it broken. A running candle (closed not true) never counts.
  const ABSORB = { minShare: 0.4, tolRows: 1, reachRows: 5, within: 30 };
  function tapeVerdict(zone, candles, row) {
    const last = candles[candles.length - 1];
    const finished = last && last.closed === true ? candles : candles.slice(0, -1);  // the newest candle only once it is closed
    const qty = zone.buy + zone.sell;
    const judge = (side, lastBar) => {
      const share = qty ? (side < 0 ? zone.sell : zone.buy) / qty : 0;
      if (lastBar === null || share < ABSORB.minShare) return null;
      const start = finished.findIndex(c => c.time >= lastBar);
      if (start < 0) return null;
      const against = c => side < 0 ? c.close < zone.price - ABSORB.tolRows * row : c.close > zone.price + ABSORB.tolRows * row;
      for (let i = start; i < finished.length && i <= start + ABSORB.within; i += 1) {
        const c = finished[i];
        if (against(c)) return null;  // the aggressors got through: no absorption
        if (side < 0 ? c.close >= zone.price + ABSORB.reachRows * row : c.close <= zone.price - ABSORB.reachRows * row) {
          const broken = finished.slice(i + 1).find(against);
          return { side, confirmed: c.time, broken: broken ? broken.time : null };
        }
      }
      return null;
    };
    const found = [judge(-1, zone.lastSell), judge(1, zone.lastBuy)].filter(Boolean);
    return found.sort((a, b) => a.confirmed - b.confirmed)[0] || null;
  }
  // END tapeVerdict
  function tapeZones() {
    const data = model && model.bubbles;
    if (!data || !data.items || !data.items.length) return [];
    const recent = model.candles.slice(-TAPE.spanCandles);
    const span = recent.length ? Math.max(...recent.map(c => c.high)) - Math.min(...recent.map(c => c.low)) : 0;
    const row = niceStep(Math.max(1e-9, span > 0 ? span / TAPE.rowsPerSpan : data.items[data.items.length - 1].price * 0.0002));
    const byRow = new Map();
    for (const item of data.items) {
      const key = Math.round(item.price / row);
      const zone = byRow.get(key) || { hits: 0, qty: 0, buy: 0, sell: 0, sum: 0, first: item, last: item, lastBuy: null, lastSell: null };
      zone.hits += 1; zone.qty += item.quantity; zone.sum += item.price * item.quantity; if (item.side > 0) zone.buy += item.quantity; else if (item.side < 0) zone.sell += item.quantity;
      if (item.side > 0) zone.lastBuy = Math.max(zone.lastBuy ?? item.bar, item.bar); else if (item.side < 0) zone.lastSell = Math.max(zone.lastSell ?? item.bar, item.bar);
      if (item.time < zone.first.time) zone.first = item;
      if (item.time > zone.last.time) zone.last = item;
      byRow.set(key, zone);
    }
    return [...byRow.values()].filter(z => z.hits >= TAPE.minHits).sort((a, b) => b.qty - a.qty).slice(0, TAPE.max)
      .map(z => ({ ...z, price: z.qty ? z.sum / z.qty : z.first.price }))
      .map(z => ({ ...z, verdict: tapeVerdict(z, model.candles, row) }));
  }
  const tape = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'top'; },  // the label sits above the bubbles
      renderer() {
        return {
          draw(target) {
            if (!tape.visible || !tape.chart || !model || model.candles.length < 2) return;
            const zones = tapeZones();
            if (!zones.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = tape.chart.timeScale();
              const range = scale.getVisibleLogicalRange();
              if (!range) return;
              const barWidth = mediaSize.width / Math.max(1, range.to - range.from);
              const n = model.candles.length;
              const seconds = Math.max(1, model.candles[n - 1].time - model.candles[n - 2].time);
              const xOf = item => {
                const center = scale.timeToCoordinate(local(item.bar));
                return center === null ? null : center + ((item.time - item.bar) / seconds - 0.5) * barWidth;
              };
              ctx.font = '600 10px ui-sans-serif, system-ui, sans-serif';
              ctx.textBaseline = 'middle';
              const unit = (model.symbol || 'BTC').replace(/USDT$/, '');
              const boxes = [];  // labels already written: a label that would cover another is left out (strongest first)
              for (const z of zones.slice().sort((a, b) => b.qty - a.qty)) {
                // A thin bar at the volume-weighted price of the zone's orders, as on the reel.
                const y = tape.series.priceToCoordinate(z.price);
                let x2 = xOf(z.last), x1 = xOf(z.first);
                if (y === null || x2 === null) continue;
                x2 += barWidth / 2;
                if (x1 === null || x2 - x1 < TAPE.minWidth) x1 = x2 - TAPE.minWidth;
                const h = TAPE.height, top = y - h / 2;
                const share = z.buy + z.sell ? z.buy / (z.buy + z.sell) : 0.5;  // orders without a side count for neither
                const rgb = share >= 0.6 ? '38,200,140' : share <= 0.4 ? '239,83,80' : '201,140,58';
                ctx.fillStyle = `rgba(${rgb},0.28)`;
                ctx.fillRect(x1, top, x2 - x1, h);
                const v = z.verdict, held = v && !v.broken;
                ctx.strokeStyle = held ? 'rgba(232,236,243,0.95)' : `rgba(${rgb},0.55)`;  // white edge = absorbed, as the white ring on bubbles
                ctx.lineWidth = held ? 1.5 : 1;
                ctx.strokeRect(x1 + 0.5, top + 0.5, x2 - x1 - 1, h - 1);
                // Plain words (Uzi 06.12.2026: "3× | 0%" was not understandable): who hit the price, how often, how much.
                const who = share >= 0.6 ? TAPE_T.buys : share <= 0.4 ? TAPE_T.sells : TAPE_T.mixed;
                const verdictText = v ? ` · ${v.side < 0 ? TAPE_T.sellersAbs : TAPE_T.buyersAbs}${v.broken ? `, ${TAPE_T.broken}` : ''}` : '';
                const label = narrow() ? `${z.hits}× ${who} · ${shortQty(z.qty)} ${unit}${verdictText}`
                  : `Tape ${model.timeframe || '?'} · ${z.hits}× ${who} · ${shortQty(z.qty)} ${unit}${verdictText}`;
                const w = ctx.measureText(label).width + 8;
                // No room right of the bar (phone, order book at the edge): the label goes left of the bar.
                const lx = x2 + 3 + w <= mediaSize.width - 60 ? x2 + 3 : Math.max(0, x1 - 3 - w);
                if (boxes.some(b => lx < b.x + b.w && b.x < lx + w && Math.abs(b.y - y) < 16)) continue;
                boxes.push({ x: lx, y, w });
                ctx.fillStyle = 'rgba(11,15,22,0.85)';
                ctx.fillRect(lx, y - 8, w, 16);
                ctx.textAlign = 'left';
                ctx.fillStyle = held ? (v.side < 0 ? '#5ee0a8' : '#ff8a87') : share >= 0.6 ? '#5ee0a8' : share <= 0.4 ? '#ff8a87' : '#e6b56a';
                ctx.fillText(label, lx + 4, y);
              }
              ctx.textAlign = 'left';
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(tape);

  // Filter (Uzi 06.12.2026: "Orders sehen, die wichtig sind"; 07.12.: "Professionalität und wirklich kalibrierte
  // Genauigkeit"). "important" draws the walls the server found (depth_profile.find_walls: big against the rows around
  // them, touching rows merged) with their standing time, measured on the server across all visitors; a wall younger
  // than a minute may still be pulled (spoofing) and is only outlined. "all" shows every row. The choice stays here.
  // A spot book on perp candles is moved by the perp-spot difference (book.shift), so a wall sits where the perp is.
  // Polled every second (Uzi 10.12.2026): BTC spot comes from the live stream; other books from the server cache (TTL).
  const DEPTH = { everyMs: 1000, maxShare: 0.22, maxPx: 200, labels: 6, gap: 15,
    symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XMRUSDT', 'PAXGUSDT'], store: 'tim-chart-depth-filter-v1' };
  const DEPTH_T = EN
    ? { important: 'Order book: important only', all: 'Order book: all', title: 'Important = several times the orders around it, standing for at least a minute (outlined: younger, may be pulled)', min: 'min', hour: 'h', fresh: 'new', least: '≥', sell: 'Sell', buy: 'Buy', spot: 'Spot book', perp: 'Perp book', moved: 'moved to perp', ends: 'book data ends', ago: 'as of', s: 's', pulled: 'pulled', eaten: 'eaten', vanished: 'gone', live: 'live stream' }
    : { important: 'Orderbuch: nur wichtige', all: 'Orderbuch: alle', title: 'Wichtig = ein Mehrfaches der Aufträge drumherum, steht seit mindestens einer Minute (nur Umriss: jünger, kann wieder verschwinden)', min: 'Min', hour: 'Std', fresh: 'neu', least: '≥', sell: 'Verkauf', buy: 'Kauf', spot: 'Spot-Orderbuch', perp: 'Perp-Orderbuch', moved: 'auf Perp-Kurs verschoben', ends: 'Ende der Buchdaten', ago: 'Stand vor', s: 's', pulled: 'weggezogen', eaten: 'gefressen', vanished: 'verschwunden', before: 'vor', live: 'Live-Strom' };
  const standText = w => {
    const m = Math.floor((w.standing_s || 0) / 60);
    if (!w.confirmed) return DEPTH_T.fresh;
    const t = m >= 60 ? `${Math.floor(m / 60)} ${DEPTH_T.hour} ${m % 60} ${DEPTH_T.min}` : `${m} ${DEPTH_T.min}`;
    return w.from_start ? `${DEPTH_T.least} ${t}` : t;  // there before TIM looked: at least this long
  };
  const depth = {
    chart: null, series: null, requestUpdate: null, visible: false, book: null, timer: null, ticket: 0, busy: null, abort: null,
    button: null, scale: 0, scaleFor: '',
    filter: (() => { try { return localStorage.getItem(DEPTH.store) || 'important'; } catch (error) { return 'important'; } })(),
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    // Bars keep their length from poll to poll: the scale follows a bigger maximum at once and a smaller one slowly,
    // so a wall does not jump because another one far away came or went (Uzi 07.12.: "unruhig").
    steady(target) {
      const id = `${symbol}|${candleMarket()}|${timeframe}|${depth.filter}`;
      if (id !== depth.scaleFor || !depth.scale) { depth.scale = target; depth.scaleFor = id; }
      else depth.scale = target > depth.scale ? target : depth.scale * 0.9 + target * 0.1;
      return depth.scale;
    },
    showButton() {
      if (!depth.button) {
        const bar = (PANE ? root : host).querySelector('.tc-live__actions');
        if (!bar) return;
        const button = document.createElement('button');
        button.type = 'button'; button.className = 'tc-tab'; button.title = DEPTH_T.title;
        button.addEventListener('click', () => {
          depth.filter = depth.filter === 'important' ? 'all' : 'important';
          try { localStorage.setItem(DEPTH.store, depth.filter); } catch (error) { /* ignore */ }
          depth.showButton();
          if (depth.requestUpdate) depth.requestUpdate();
        });
        bar.prepend(button);
        depth.button = button;
      }
      depth.button.hidden = !depth.visible;
      depth.button.textContent = depth.filter === 'important' ? DEPTH_T.important : DEPTH_T.all;
      depth.button.setAttribute('aria-pressed', depth.filter === 'important' ? 'true' : 'false');
    },
    async poll() {
      clearTimeout(depth.timer);
      depth.showButton();
      if (!depth.visible || !running || !DEPTH.symbols.includes(symbol)) { depth.stop(); if (depth.requestUpdate) depth.requestUpdate(); return; }
      const shown = candleMarket();
      const key = symbol + '|' + shown + '|' + timeframe;
      if (depth.busy === key) return;  // the same book is already on its way; its answer schedules the next poll
      if (depth.abort) depth.abort.abort();
      const ticket = ++depth.ticket;
      const abort = new AbortController();
      depth.busy = key; depth.abort = abort;
      try {
        const response = await fetch(`/api/chart/depth?symbol=${encodeURIComponent(symbol)}&market=${encodeURIComponent(shown)}&tf=${encodeURIComponent(timeframe)}`, { cache: 'no-store', signal: abort.signal });
        if (response.ok) {
          const book = await response.json();
          if (ticket === depth.ticket && book && book.symbol === symbol) { book.shown = shown; depth.book = book; }
        }
      } catch (error) { /* aborted or offline: keep the last book; the next poll tries again */ }
      if (ticket !== depth.ticket) return;  // a newer poll took over
      depth.busy = null; depth.abort = null;
      if (depth.requestUpdate) depth.requestUpdate();
      if (ticket === depth.ticket && depth.visible && running) depth.timer = setTimeout(depth.poll, DEPTH.everyMs);
    },
    stop() {
      clearTimeout(depth.timer);
      depth.ticket += 1;  // an answer still on its way is ignored
      if (depth.abort) depth.abort.abort();
      depth.busy = null; depth.abort = null; depth.book = null; depth.scale = 0;
      if (depth.button) depth.button.hidden = !depth.visible;
    },
    view: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            const book = depth.book;
            if (!depth.visible || !depth.series || !book || !book.max_qty || !book.step || book.symbol !== symbol || book.shown !== candleMarket()) return;  // never the other market's book
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const important = depth.filter === 'important';
              const shift = Number(book.shift) || 0, step = book.step;
              const unit = symbol.replace(/USDT$/, '');
              const y = price => depth.series.priceToCoordinate(price + shift);
              const right = mediaSize.width, H = mediaSize.height;
              const maxW = Math.min(DEPTH.maxPx, right * DEPTH.maxShare);
              // Blocks: an ask row holds the orders between price - step and price, a bid row between price and
              // price + step; a wall spans its rows low..high.
              const blocks = [];
              if (important) {
                for (const w of book.important || []) {
                  const ask = w.side === 'ask';
                  blocks.push({ ask, top: ask ? w.high : w.high + step, bottom: ask ? w.low - step : w.low, qty: w.qty, wall: w });
                }
              } else {
                for (const [list, ask] of [[book.asks || [], true], [book.bids || [], false]]) {
                  for (const [price, qty] of list) blocks.push({ ask, top: ask ? price : price + step, bottom: ask ? price - step : price, qty });
                }
              }
              const shown = [];
              for (const b of blocks) {
                const ya = y(b.top), yb = y(b.bottom);
                if (ya === null || yb === null) continue;
                const top = Math.min(ya, yb), h = Math.max(important ? 3 : 1, Math.abs(yb - ya) - 0.5);
                if (top > H || top + h < 0) continue;
                shown.push({ ...b, y0: top, h });
              }
              if (shown.length) {
                const scale = depth.steady(Math.max(...shown.map(b => b.qty)));
                const named = important ? null : new Set((book.walls || []).map(w => (w.side === 'ask' ? 'a' : 'b') + w.price));
                for (const b of shown) {
                  const w = Math.max(2, Math.min(maxW, maxW * b.qty / scale));
                  const rgb = b.ask ? '239,83,80' : '38,200,140';
                  const young = important && b.wall && !b.wall.confirmed;
                  ctx.fillStyle = `rgba(${rgb},${young ? 0.18 : important ? 0.78 : 0.5})`;
                  ctx.fillRect(right - w, b.y0, w, b.h);
                  if (young) {
                    ctx.strokeStyle = `rgba(${rgb},0.85)`; ctx.lineWidth = 1;
                    ctx.strokeRect(right - w + 0.5, b.y0 + 0.5, w - 1, Math.max(1, b.h - 1));
                  }
                  b.w = w;
                  b.named = important ? b.wall && b.wall.confirmed : named.has((b.ask ? 'a' : 'b') + (b.ask ? b.top : b.bottom));
                }
                // Labels in one column left of the bars, sorted top to bottom and pushed apart instead of dropped, each
                // with a thin line to its wall when it had to move (Uzi 07.12.: labels on top of each other).
                const labels = shown.filter(b => b.named).sort((a, b) => b.qty - a.qty).slice(0, DEPTH.labels * 2)
                  .map(b => ({ b, want: b.y0 + b.h / 2 })).sort((a, b) => a.want - b.want);
                let last = -Infinity;
                for (const l of labels) { l.at = Math.max(l.want, last + DEPTH.gap, 8); last = l.at; }
                let floor = H - 22;
                for (let i = labels.length - 1; i >= 0; i -= 1) { labels[i].at = Math.min(labels[i].at, floor); floor = labels[i].at - DEPTH.gap; }
                ctx.font = '600 10px ui-sans-serif, system-ui, sans-serif';
                ctx.textBaseline = 'middle'; ctx.textAlign = 'right';
                const col = right - maxW - 8;
                for (const { b, want, at } of labels) {
                  if (at < 4) continue;
                  const w = b.wall;
                  // The book's own price (round numbers like 49 000 stay round); the bar itself sits at the perp price.
                  const where = w ? (w.low === w.high ? fmt(w.peak) : `${fmt(w.low)}–${fmt(w.high)}`) : fmt(b.ask ? b.top : b.bottom);
                  const text = w ? `${b.ask ? DEPTH_T.sell : DEPTH_T.buy} ${where} · ${shortQty(b.qty)} ${unit} · ${standText(w)}` : `${where} · ${shortQty(b.qty)}`;
                  const tw = ctx.measureText(text).width + 8;
                  ctx.fillStyle = 'rgba(11,15,22,0.86)';
                  ctx.fillRect(col - tw, at - 7, tw, 14);
                  ctx.fillStyle = b.ask ? '#ff8a87' : '#5ee0a8';
                  ctx.fillText(text, col - 4, at);
                  ctx.strokeStyle = b.ask ? 'rgba(255,138,135,0.55)' : 'rgba(94,224,168,0.55)'; ctx.lineWidth = 1;
                  ctx.beginPath(); ctx.moveTo(col, at); ctx.lineTo(right - b.w - 2, want); ctx.stroke();
                }
              }
              // Vanished walls (Uzi 10.12.2026 "go wand", depth_profile.classify): a dashed outline where a standing wall
              // was, with what happened to it: pulled (price came near, the wall left: the spoofing case), eaten (price
              // reached it), gone (price far away). A hint only: the book is read every few seconds.
              if (important) {
                ctx.font = '600 9px ui-sans-serif, system-ui, sans-serif'; ctx.textBaseline = 'middle'; ctx.textAlign = 'right';
                for (const g of book.gone || []) {
                  const ask = g.side === 'ask';
                  const ya = y(ask ? g.high : g.high + step), yb = y(ask ? g.low - step : g.low);
                  if (ya === null || yb === null) continue;
                  const top = Math.min(ya, yb), h = Math.max(3, Math.abs(yb - ya) - 0.5);
                  if (top > H || top + h < 0) continue;
                  const color = g.kind === 'pulled' ? '250,204,21' : g.kind === 'eaten' ? (ask ? '239,83,80' : '38,200,140') : '148,163,184';
                  const w = 46;
                  ctx.setLineDash([3, 2]); ctx.strokeStyle = `rgba(${color},0.8)`; ctx.lineWidth = 1;
                  ctx.strokeRect(right - w + 0.5, top + 0.5, w - 1, Math.max(1, h - 1));
                  ctx.setLineDash([]);
                  const m = Math.round((g.ago_s || 0) / 60);
                  const text = `${DEPTH_T[g.kind] || g.kind} · ${shortQty(g.qty)} ${unit}${EN ? ` · ${m} ${DEPTH_T.min} ago` : ` · ${DEPTH_T.before} ${m} ${DEPTH_T.min}`}`;
                  const tw = ctx.measureText(text).width + 6;
                  ctx.fillStyle = 'rgba(11,15,22,0.8)'; ctx.fillRect(right - w - tw - 2, top + h / 2 - 6, tw, 12);
                  ctx.fillStyle = `rgba(${color},0.95)`; ctx.fillText(text, right - w - 5, top + h / 2);
                }
              }
              // Where the book read ends: beyond it nothing is known, an empty space there is not an empty book.
              ctx.setLineDash([3, 3]); ctx.strokeStyle = 'rgba(148,163,184,0.45)'; ctx.lineWidth = 1;
              ctx.font = '500 9px ui-sans-serif, system-ui, sans-serif'; ctx.textAlign = 'right'; ctx.fillStyle = 'rgba(148,163,184,0.8)';
              for (const [edge, ask] of [[book.high, true], [book.low, false]]) {
                const ye = edge == null ? null : y(edge);
                if (ye === null || ye < 0 || ye > H) continue;
                ctx.beginPath(); ctx.moveTo(right - maxW, Math.round(ye) + 0.5); ctx.lineTo(right, Math.round(ye) + 0.5); ctx.stroke();
                ctx.fillText(DEPTH_T.ends, right - 4, ye + (ask ? -6 : 7));
              }
              ctx.setLineDash([]);
              // Source and age in one line at the foot: which book, moved by how much, how old.
              const age = Math.max(0, Math.round((Date.now() - Date.parse(book.as_of || '')) / 1000));
              const parts = [book.market === 'spot' ? DEPTH_T.spot : DEPTH_T.perp];
              if (book.live) parts.push(DEPTH_T.live);  // live stream (depth_stream.py): read every second
              if (shift) parts.push(`${DEPTH_T.moved} ${shift > 0 ? '+' : '−'}${fmt(Math.abs(shift))}`);
              if (Number.isFinite(age)) parts.push(`${DEPTH_T.ago} ${age} ${DEPTH_T.s}`);
              ctx.font = '500 9px ui-sans-serif, system-ui, sans-serif'; ctx.textAlign = 'right';
              const foot = parts.join(' · '), fw = ctx.measureText(foot).width + 8;
              ctx.fillStyle = 'rgba(11,15,22,0.75)'; ctx.fillRect(right - fw - 2, H - 15, fw, 13);
              ctx.fillStyle = 'rgba(203,213,225,0.85)'; ctx.fillText(foot, right - 6, H - 8);
              ctx.textAlign = 'left';
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(depth);

  // ExoCharts workspace from the PDF (Resources_PDF, 15.11.2026): the settings the trader shows, one place.
  // Source and limits: docs/dashboard/EXO_LAYOUT_ABGLEICH.md (what TIM can show with its own Binance/Bybit data).
  // vwap: weekly VWAP with shaded ±1σ/±2σ. bubbles: Leviathan thresholds, multiples of the average order.
  // vp: "Volume Profile with node detection" display settings. vpoc: quantifytools "Time & volume point of control".
  const EXO = {
    bubbles: { small: 2, medium: 3, large: 4.5 },
    vp: { lookback: 240, valueArea: 0.7, placement: 'right', rows: 130, width: 40, offset: 13, nodeRadius: 3, hvn: 0.55, lvn: 0.3 },
    vpoc: { threshold: 0.5, buy: '#1e5cff', sell: '#ff3d8f', exceeded: '#ff9800', trapped: '#ef5350' },
    vwap: { fill2: 'rgba(63,208,201,0.06)', fill1: 'rgba(63,208,201,0.07)' },
  };
  const barPixels = (scale, width) => {
    const range = scale.getVisibleLogicalRange();
    return range ? width / Math.max(1, range.to - range.from) : 8;
  };

  // Shaded area between the weekly VWAP's ±1σ and ±2σ curves (layer "vwap_bands"), as on the ExoCharts screenshot.
  const vwapFill = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!vwapFill.visible || !vwapFill.chart || !model || !model.drawings) return;
            const curve = suffix => { const d = model.drawings.find(x => x.group === 'vwap_bands' && x.curve && x.name.endsWith(suffix)); return d ? d.curve : null; };
            const pairs = [[curve('+2σ'), curve('−2σ'), EXO.vwap.fill2], [curve('+1σ'), curve('−1σ'), EXO.vwap.fill1]];
            target.useMediaCoordinateSpace(({ context: ctx }) => {
              const scale = vwapFill.chart.timeScale();
              for (const [upper, lower, color] of pairs) {
                if (!upper || !lower || upper.length < 2 || upper.length !== lower.length) continue;
                const top = [], bottom = [];
                for (let i = 0; i < upper.length; i++) {
                  const x = scale.timeToCoordinate(local(upper[i][0]));
                  const yu = vwapFill.series.priceToCoordinate(upper[i][1]), yl = vwapFill.series.priceToCoordinate(lower[i][1]);
                  if (x === null || yu === null || yl === null) continue;
                  top.push([x, yu]); bottom.push([x, yl]);
                }
                if (top.length < 2) continue;
                ctx.beginPath();
                top.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
                for (let i = bottom.length - 1; i >= 0; i--) ctx.lineTo(bottom[i][0], bottom[i][1]);
                ctx.closePath();
                ctx.fillStyle = color;
                ctx.fill();
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(vwapFill);

  // Gamma level with a standing order book wall (layer "gamma_ob", gamma_zones.py): a band from the moment the
  // wall appeared to the right edge. The line and its name come from the normal level drawing.
  const zoneFill = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!zoneFill.visible || !zoneFill.chart || !model || !model.drawings || !model.candles.length) return;
            const zones = model.drawings.filter(d => d.group === 'gamma_ob' && Array.isArray(d.band));
            if (!zones.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = zoneFill.chart.timeScale();
              const first = model.candles[0].time;
              for (const zone of zones) {
                const from = Math.max(first, zone.t1 || Math.floor(Date.parse(zone.start) / 1000));  // t1: start snapped to a candle
                let x0 = scale.timeToCoordinate(local(from));
                if (x0 === null) x0 = scale.timeToCoordinate(local(first));
                const y0 = zoneFill.series.priceToCoordinate(zone.band[1]), y1 = zoneFill.series.priceToCoordinate(zone.band[0]);
                if (x0 === null || y0 === null || y1 === null) continue;
                // An earlier zone (Uzi 11.12.2026) ends where it stopped standing and is drawn fainter than a live one.
                let right = mediaSize.width;
                if (zone.end) {
                  const x1 = scale.timeToCoordinate(local(zone.t2));
                  if (x1 === null || x1 < 0) continue;
                  right = Math.min(mediaSize.width, x1);
                }
                const left = Math.max(0, x0), height = Math.max(4, y1 - y0);
                if (right - left < 1) continue;
                ctx.fillStyle = zone.past ? 'rgba(255,210,74,0.13)' : 'rgba(255,210,74,0.26)';
                ctx.fillRect(left, y0, right - left, height);
                ctx.strokeStyle = zone.past ? 'rgba(255,210,74,0.35)' : 'rgba(255,210,74,0.55)';
                ctx.lineWidth = 1;
                ctx.strokeRect(left + 0.5, y0 + 0.5, right - left - 1, height - 1);
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(zoneFill);

  // TIM overview (layer "overview", overview.py): the zone at the price and the two next ones above and below, across the
  // chart, with their names at the right. Stronger colour = several layers meet there. Neutral colours, no direction.
  const overview = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    near() {
      const all = (model && model.overview && model.overview.zones) || [], last = model && model.last;
      return all.filter(z => z.high < last).slice(-2).concat(all.filter(z => z.low <= last && z.high >= last), all.filter(z => z.low > last).slice(0, 2));
    },
    autoscaleInfo() {  // the next zones stay in view, a far one never squeezes the candles
      if (!this.visible) return null;
      const reach = { week: 0.08, month: 0.15 }[model.overview && model.overview.view] || 0.04;
      const close = this.near().filter(z => Math.abs(z.low / model.last - 1) < reach && Math.abs(z.high / model.last - 1) < reach);
      return close.length ? { priceRange: { minValue: Math.min(...close.map(z => z.low)), maxValue: Math.max(...close.map(z => z.high)) } } : null;
    },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!overview.visible || !overview.series || !model) return;
            const shown = overview.near();
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              ctx.font = '600 12px system-ui, sans-serif'; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
              let under = -Infinity;
              for (const zone of shown.sort((a, b) => b.high - a.high)) {
                const top = overview.series.priceToCoordinate(zone.high), bottom = overview.series.priceToCoordinate(zone.low);
                if (top === null || bottom === null) continue;
                const middle = (top + bottom) / 2, height = Math.max(5, bottom - top), several = zone.layers.length > 1;
                ctx.fillStyle = several ? 'rgba(240,207,107,0.20)' : 'rgba(150,170,195,0.13)';
                ctx.fillRect(0, middle - height / 2, mediaSize.width, height);
                const names = EN ? zone.en : zone.de;
                const text = names[0] + (names.length > 1 ? ` +${names.length - 1}` : '');
                const y = Math.max(middle, under + 17); under = y;
                if (middle < 0 || middle > mediaSize.height) continue;
                const width = ctx.measureText(text).width;
                ctx.fillStyle = 'rgba(11,15,22,0.82)'; ctx.fillRect(mediaSize.width - width - 14, y - 8, width + 10, 16);
                ctx.fillStyle = several ? '#f0cf6b' : '#c3cad6'; ctx.fillText(text, mediaSize.width - 9, y);
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(overview);

  // Elliott wave (layer "elliott", elliott.py): one possible count as a line with its numbers, the price that ends it as a
  // dashed line and one sentence at the top left, also when there is no count. A drawing aid, no signal.
  const ELLIOTT_TF = { '1h': '1h', '4h': '4h', '1d': EN ? 'day' : 'Tag' };
  const elliott = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() {  // the turning points in view keep room for their numbers and for the sentence at the top
      if (!this.visible || !model || !model.elliott || !this.chart) return null;
      const seen = this.chart.timeScale().getVisibleRange();
      const prices = model.elliott.points.filter(p => !seen || local(p.time) >= seen.from).map(p => p.price);
      if (prices.length < 2) return null;
      const low = Math.min(...prices), high = Math.max(...prices), room = (high - low) * 0.12;
      return { priceRange: { minValue: low - room, maxValue: high + room } };
    },
    paneViews() { return [this.view]; },
    text() {
      const name = ELLIOTT_TF[model.timeframe], e = model.elliott;
      if (symbol === 'USDTD') return EN ? 'Elliott wave: not for USDT.D' : 'Elliott Wave: nicht für USDT.D';
      if (!name) return EN ? 'Elliott wave: only on 1h, 4h and day' : 'Elliott Wave: nur auf 1h, 4h und Tag';
      if (!e) return EN ? `Elliott ${name}: no valid count right now` : `Elliott ${name}: gerade keine gültige Zählung`;
      return EN ? `Elliott ${name}: maybe wave ${e.wave}, no signal` : `Elliott ${name}: evtl. Welle ${e.wave}, kein Signal`;
    },
    view: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            if (!elliott.visible || !elliott.series || !model) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const color = '#d9a7ff', back = 'rgba(11,15,22,0.82)', e = model.elliott;
              ctx.textBaseline = 'middle'; ctx.font = '600 12px system-ui, sans-serif';
              if (e) {
                const scale = elliott.chart.timeScale();
                const at = e.points.map(p => ({ x: scale.timeToCoordinate(local(p.time)), y: elliott.series.priceToCoordinate(p.price), wave: p.wave }))
                  .filter(p => p.x !== null && p.y !== null);
                ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.beginPath();
                at.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y))); ctx.stroke();
                ctx.textAlign = 'center';
                e.points.length === at.length && at.forEach((p, i) => {
                  if (!p.wave) return;
                  const y = p.y + (p.y < at[i - 1].y ? -15 : 15);  // above a high, below a low
                  ctx.fillStyle = back; ctx.beginPath(); ctx.arc(p.x, y, 10, 0, 2 * Math.PI); ctx.fill();
                  ctx.lineWidth = 1.5; ctx.stroke(); ctx.fillStyle = color; ctx.fillText(p.wave, p.x, y + 0.5);
                });
                const y = elliott.series.priceToCoordinate(e.end);
                if (y !== null && y > 0 && y < mediaSize.height) {
                  ctx.lineWidth = 1; ctx.setLineDash([6, 5]); ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(mediaSize.width, y); ctx.stroke(); ctx.setLineDash([]);
                  const end = EN ? `Count ends at a close ${e.end_below ? 'below' : 'above'} ${fmt(e.end)}` : `Zählung endet bei Schlusskurs ${e.end_below ? 'unter' : 'über'} ${fmt(e.end)}`;
                  ctx.textAlign = 'left'; ctx.fillStyle = back; ctx.fillRect(6, y - 9, ctx.measureText(end).width + 12, 18);
                  ctx.fillStyle = color; ctx.fillText(end, 12, y + 0.5);
                }
              }
              const say = elliott.text();
              ctx.textAlign = 'left'; ctx.fillStyle = back; ctx.fillRect(6, 6, ctx.measureText(say).width + 12, 20);
              ctx.fillStyle = color; ctx.fillText(say, 12, 16.5);
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(elliott);

  // Monkey Bands (Uzi 28.12.2026, after the MMT indicator; monkey_bands.py): per candle up to four zones at a fixed
  // distance from its close, green below = more buy orders waiting there, red above = more sell orders, three strengths.
  // One line at the bottom left says what counts right now or why nothing is drawn yet. Display only, no signal.
  const MONKEY = { bull: ['rgba(38,120,105,0.45)', 'rgba(58,176,152,0.62)', 'rgba(128,250,224,0.88)'],
    bear: ['rgba(120,30,42,0.50)', 'rgba(186,48,62,0.65)', 'rgba(255,92,106,0.90)'] };
  const monkey = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    zones(point) {  // [low, high, strength] of the lit bands of one candle
      return model.monkey.bands.map(([inner, outer], i) => {
        const s = point[2 + i], side = s > 0 ? -1 : 1;
        const a = point[1] * (1 + side * inner / 100), b = point[1] * (1 + side * outer / 100);
        return [Math.min(a, b), Math.max(a, b), s];
      }).filter(zone => zone[2]);
    },
    autoscaleInfo() {  // the lit zones in view fit on the scale
      if (!this.visible || !model || !model.monkey || !this.chart) return null;
      const seen = this.chart.timeScale().getVisibleRange();
      const zones = model.monkey.points.filter(p => !seen || (local(p[0]) >= seen.from && local(p[0]) <= seen.to)).flatMap(p => this.zones(p));
      return zones.length ? { priceRange: { minValue: Math.min(...zones.map(z => z[0])), maxValue: Math.max(...zones.map(z => z[1])) } } : null;
    },
    paneViews() { return [this.view, this.note]; },
    text() {
      if (symbol !== 'BTCUSDT') return EN ? 'Monkey Bands: BTC only' : 'Monkey Bands: nur für BTC';
      const m = model.monkey;
      if (!m) return EN ? 'Monkey Bands: no reading yet' : 'Monkey Bands: noch keine Messung';
      const since = `${EN ? 'recorded since' : 'Aufnahme seit'} ${FULL_FMT.format(new Date(Date.parse(m.since)))}`;
      if (!m.now || m.now.every(b => b.ratio === null)) return `Monkey Bands: ${EN ? 'no fresh reading' : 'keine frische Messung'} · ${since}`;
      const words = EN ? ['weak', 'medium', 'strong'] : ['schwach', 'mittel', 'stark'];
      const lit = m.now.map((b, i) => [b, m.bands[i], m.venues[i]]).filter(([b]) => b.strength || b.flipped || b.ratio === null).map(([b, edges, venues]) => {
        const s = b.strength, side = s > 0 ? (EN ? 'buyers' : 'Käufer') : (EN ? 'sellers' : 'Verkäufer');
        const say = s ? `${side} ${words[Math.abs(s) - 1]}` : b.ratio === null ? (EN ? 'no data' : 'keine Daten') : (EN ? 'just flipped' : 'gerade gekippt');
        return `${say} (${edges.map(v => v.toLocaleString(EN ? 'en-US' : 'de-DE')).join('–')} %${s && venues < 3 ? `, ${EN ? `only ${venues} exchanges` : `nur ${venues} Börsen`}` : ''})`;
      });
      return `Monkey Bands: ${lit.join(', ') || (EN ? 'balanced' : 'ausgeglichen')} · ${since}`;
    },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!monkey.visible || !monkey.chart || !model) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = monkey.chart.timeScale(), width = scale.options().barSpacing;
              for (const point of model.monkey ? model.monkey.points : []) {
                const x = scale.timeToCoordinate(local(point[0]));
                if (x === null || x < -width || x > mediaSize.width + width) continue;
                const left = Math.round(x - width / 2), right = Math.max(left + 1, Math.round(x + width / 2));
                for (const [low, high, s] of monkey.zones(point)) {
                  const top = monkey.series.priceToCoordinate(high), bottom = monkey.series.priceToCoordinate(low);
                  if (top === null || bottom === null) continue;
                  ctx.fillStyle = (s > 0 ? MONKEY.bull : MONKEY.bear)[Math.abs(s) - 1];
                  ctx.fillRect(left, top, right - left, Math.max(1, bottom - top));
                }
              }
            });
          },
        };
      },
    },
    note: {  // over the volume bars; wraps on a phone
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            if (!monkey.visible || !monkey.chart || !model) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              ctx.font = '600 11px system-ui, sans-serif'; ctx.textBaseline = 'middle'; ctx.textAlign = 'left';
              const lines = [];
              for (const word of monkey.text().split(' ')) {
                const longer = lines.length ? `${lines[lines.length - 1]} ${word}` : word;
                if (lines.length && ctx.measureText(longer).width <= mediaSize.width - 24) lines[lines.length - 1] = longer;
                else lines.push(word);
              }
              const top = mediaSize.height - 8 - 15 * lines.length;
              ctx.fillStyle = 'rgba(11,15,22,0.82)';
              ctx.fillRect(6, top - 2, Math.max(...lines.map(line => ctx.measureText(line).width)) + 12, 15 * lines.length + 4);
              ctx.fillStyle = '#80fae0';
              lines.forEach((line, i) => ctx.fillText(line, 12, top + 7.5 + 15 * i));
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(monkey);

  // Options per strike (layer "gex", Gamma V2): three separate columns at the right edge, never on one scale:
  // open interest (observed, BTC), GEX (model, USD per 1 %) and 24 h option volume (observed, BTC).
  // Colour says the option type (calls blue, puts orange), not long or short. Display only, no signal.
  const gexBars = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            const gex = model && model.gex;
            if (!gexBars.visible || !gexBars.series || !gex || !gex.strikes || !gex.strikes.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const rows = gex.strikes.map(([strike, callGex, putGex, callOi, putOi, callVol, putVol]) => ({ strike, callGex, putGex, callOi, putOi, callVol, putVol })).sort((a, b) => a.strike - b.strike);
              const fmtBtc = v => `${Math.round(v).toLocaleString(EN ? 'en-US' : 'de-DE')} ${gex.currency || ''}`;
              const columns = [
                { title: EN ? 'OI (8 h old)' : 'OI (8 h alt)', call: r => r.callOi, put: r => r.putOi, fmt: fmtBtc },
                { title: EN ? 'GEX (model)' : 'GEX (Modell)', call: r => r.callGex, put: r => -r.putGex, fmt: v => `${(v / 1e6).toFixed(1)} ${EN ? 'M$' : 'Mio $'}/1 %` },
                { title: 'Vol 24 h', call: r => r.callVol, put: r => r.putVol, fmt: fmtBtc },
              ];
              const step = rows.length > 1 ? Math.min(...rows.slice(1).map((r, i) => r.strike - rows[i].strike).filter(d => d > 0)) : 1000;
              const colWidth = mediaSize.width * 0.075, gap = 10, maxWidth = colWidth - gap;
              columns.forEach((column, index) => {
                const right = mediaSize.width - 2 - (columns.length - 1 - index) * colWidth;
                const max = Math.max(...rows.map(r => Math.max(column.call(r) || 0, column.put(r) || 0)), 1e-12);
                for (const r of rows) {
                  const yTop = gexBars.series.priceToCoordinate(r.strike + step * 0.4), yBottom = gexBars.series.priceToCoordinate(r.strike - step * 0.4);
                  if (yTop === null || yBottom === null) continue;
                  const height = Math.max(2, yBottom - yTop), half = height / 2;
                  [[column.call(r), 'rgba(78,168,255,0.7)', yTop], [column.put(r), 'rgba(255,159,67,0.7)', yTop + half]].forEach(([value, color, y]) => {
                    if (!(value > 0)) return;
                    const w = Math.max(1, maxWidth * value / max);
                    ctx.fillStyle = color; ctx.fillRect(right - w, y, w, Math.max(1, half - 0.5));
                  });
                }
                // Title and scale at the top of the column, on their own backdrop so no bar runs through them.
                ctx.fillStyle = 'rgba(11,14,20,0.92)'; ctx.fillRect(right - maxWidth, 2, maxWidth, 28);
                ctx.textAlign = 'right'; ctx.textBaseline = 'middle'; ctx.fillStyle = '#c0c6d4'; ctx.font = '10px system-ui, sans-serif';
                ctx.fillText(column.title, right, 10);
                ctx.fillStyle = '#8a94a6';
                ctx.fillText(max > 1e-11 ? `max ${column.fmt(max)}` : (EN ? 'no data' : 'keine Daten'), right, 22);
              });
              // Header: the assumption first and large, then regime, then where the numbers come from.
              const net = gex.net, mio = net == null ? null : (net / 1e6);
              const regimeText = gex.regime === 'NEGATIVE_GAMMA'
                ? (EN ? 'Model GEX negative: hedging could amplify moves' : 'Modell-GEX negativ: Absicherung könnte verstärken')
                : gex.regime === 'UNKNOWN_GAMMA' ? (EN ? 'Model GEX unknown: data incomplete, no total' : 'Modell-GEX unbekannt: Daten unvollständig, keine Summe')
                : gex.regime === 'POSITIVE_GAMMA' ? (EN ? 'Model GEX positive: hedging could dampen moves' : 'Modell-GEX positiv: Absicherung könnte dämpfen') : (EN ? 'Model GEX neutral' : 'Modell-GEX neutral');
              const stamp = gex.source_as_of || gex.as_of;
              ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
              ctx.fillStyle = '#ffb020'; ctx.font = 'bold 12px system-ui, sans-serif';
              ctx.fillText(EN ? 'ASSUMPTION, not observed: dealers long calls, short puts' : 'ANNAHME, nicht beobachtet: Händler long Calls, short Puts', 10, 16);
              ctx.fillStyle = '#e6e9f0'; ctx.font = '12px system-ui, sans-serif';
              ctx.fillText(`${regimeText}${mio === null ? '' : ` (${mio.toFixed(1)} ${EN ? 'M$' : 'Mio $'} / 1 %)`}`, 10, 32);
              ctx.fillStyle = '#8a94a6'; ctx.font = '10px system-ui, sans-serif';
              const gexUnit = gex.currency || (model.symbol || 'BTC').replace(/USDT$/, '');
              const gexSpot = gex.spot ? Math.round(gex.spot).toLocaleString(EN ? 'en-US' : 'de-DE') : '?', gexTail = `${EN ? 'blue calls, orange puts' : 'blau Calls, orange Puts'} · ${EN ? 'no signal' : 'kein Signal'}`;
              // Runde 4: a narrow chart gets the old foot back (7e047b21): no unit, only the clock time.
              ctx.fillText(narrow() ? `Deribit, index ${gexSpot}${stamp ? ` · ${stamp.slice(11, 16)} UTC` : ''} · ${gexTail}`
                : `Deribit, ${gexUnit} index ${gexSpot}${stamp ? ` · ${stamp.slice(0, 10)} ${stamp.slice(11, 16)} UTC` : ''} · ${gexTail}`, 10, 46);
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(gexBars);

  // Volume profile of the last N candles (EXO.vp: lookback 240, rows 130, value area 70 %, width 40, offset 13, right)
  // with node detection: high-volume nodes (local peaks) brighter, low-volume nodes (troughs) as dotted lines.
  // Built from the footprint rows of the shown candles, so it needs TIM's trades (5m and above) like the footprint.
  function rangeProfile() {
    const fpData = model && model.footprint;
    if (!fpData || !fpData.bars || !fpData.bars.length) return null;
    const cfg = EXO.vp;
    const bars = fpData.bars.slice(-cfg.lookback);
    let low = Infinity, high = -Infinity;
    for (const bar of bars) for (const [price] of bar.levels) { low = Math.min(low, price); high = Math.max(high, price + fpData.step); }
    if (!(high > low)) return null;
    const size = Math.max((high - low) / cfg.rows, fpData.step);
    const count = Math.max(1, Math.ceil((high - low) / size - 1e-9));
    const volume = new Array(count).fill(0), delta = new Array(count).fill(0), buys = new Array(count).fill(0);
    for (const bar of bars) for (const [price, bid, ask] of bar.levels) {
      const index = Math.min(count - 1, Math.floor((price - low) / size + 1e-9));
      volume[index] += bid + ask; delta[index] += ask - bid; buys[index] += ask;
    }
    const total = volume.reduce((a, b) => a + b, 0);
    if (!(total > 0)) return null;
    let poc = 0;
    volume.forEach((v, i) => { if (v > volume[poc]) poc = i; });
    let lo = poc, hi = poc, inside = volume[poc];
    while (inside < total * cfg.valueArea && (lo > 0 || hi < count - 1)) {  // grow toward the larger neighbour row
      const down = lo > 0 ? volume[lo - 1] : -1, up = hi < count - 1 ? volume[hi + 1] : -1;
      if (up >= down) { hi++; inside += volume[hi]; } else { lo--; inside += volume[lo]; }
    }
    const max = volume[poc];
    const hvn = [], lvn = [];
    for (let i = 0; i < count; i++) {
      let peak = volume[i] >= cfg.hvn * max, trough = volume[i] > 0 && volume[i] <= cfg.lvn * max;
      for (let k = Math.max(0, i - cfg.nodeRadius); k <= Math.min(count - 1, i + cfg.nodeRadius); k++) {
        if (volume[k] > volume[i]) peak = false;
        if (volume[k] < volume[i]) trough = false;
      }
      if (peak && i !== poc) hvn.push(i);
      if (trough && i > lo && i < hi) lvn.push(i);
    }
    return { low, size, count, volume, delta, buys, poc, lo, hi, max, hvn: new Set(hvn), lvn, bars: bars.length, total };
  }
  const vpr = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!vpr.visible || !vpr.chart || !model || !model.candles.length) return;
            const profile = rangeProfile();
            if (!profile) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = vpr.chart.timeScale();
              const lastX = scale.timeToCoordinate(local(model.candles[model.candles.length - 1].time));
              if (lastX === null) return;
              const barW = barPixels(scale, mediaSize.width);
              // Uzi 07.12.2026 "volumen profile mit delta": with the order book at the right edge the profile moves to
              // the left edge, so the two never overlap.
              const left = depth.visible;
              const maxWidth = left ? Math.min(EXO.vp.width * barW, mediaSize.width * 0.18) : EXO.vp.width * barW;
              const x0 = left ? 4 : lastX + EXO.vp.offset * barW;
              if (x0 > mediaSize.width) return;
              const unit = maxWidth / profile.max;
              const deltaMax = Math.max(...profile.delta.map(Math.abs), 1e-12);
              for (let i = 0; i < profile.count; i++) {
                const price = profile.low + i * profile.size;
                const yTop = vpr.series.priceToCoordinate(price + profile.size), yBottom = vpr.series.priceToCoordinate(price);
                if (yTop === null || yBottom === null || !profile.volume[i]) continue;
                const inValue = i >= profile.lo && i <= profile.hi;
                // Volume split by aggressor: market sells (red) first, market buys (green) after; brighter in the value area.
                const a = inValue ? 0.55 : 0.25, h = Math.max(1, yBottom - yTop - 0.5);
                const width = Math.max(1, profile.volume[i] * unit), buyW = width * profile.buys[i] / profile.volume[i];
                ctx.fillStyle = `rgba(239,83,80,${a})`; ctx.fillRect(x0, yTop + 0.5, width - buyW, h);
                ctx.fillStyle = `rgba(38,166,154,${a})`; ctx.fillRect(x0 + width - buyW, yTop + 0.5, buyW, h);
                if (i === profile.poc || profile.hvn.has(i)) {
                  ctx.strokeStyle = i === profile.poc ? 'rgba(245,197,66,0.95)' : 'rgba(120,175,255,0.8)'; ctx.lineWidth = 1;
                  ctx.strokeRect(x0 + 0.5, yTop + 0.5, width - 1, Math.max(1, h - 1));
                }
                // Delta of the row as a thin bar right after the row: green = more buying, red = more selling.
                const d = profile.delta[i], dw = Math.abs(d) / deltaMax * maxWidth * 0.35;
                if (dw >= 1) {
                  ctx.fillStyle = d > 0 ? 'rgba(38,166,154,0.9)' : 'rgba(239,83,80,0.9)';
                  ctx.fillRect(x0 + width + 3, yTop + 0.5 + h * 0.25, dw, Math.max(1, h * 0.5));  // right after its own row
                }
              }
              ctx.save();
              ctx.setLineDash([2, 3]); ctx.lineWidth = 1; ctx.strokeStyle = 'rgba(160,170,190,0.7)';
              for (const i of profile.lvn) {
                const y = vpr.series.priceToCoordinate(profile.low + (i + 0.5) * profile.size);
                if (y === null) continue;
                ctx.beginPath(); ctx.moveTo(x0 - 12, y); ctx.lineTo(x0 + maxWidth * 0.6, y); ctx.stroke();
              }
              ctx.restore();
              const yPoc = vpr.series.priceToCoordinate(profile.low + (profile.poc + 0.5) * profile.size);
              if (yPoc !== null) {
                ctx.strokeStyle = 'rgba(245,197,66,0.9)'; ctx.lineWidth = 1;
                ctx.beginPath(); ctx.moveTo(Math.max(0, x0 - 40), yPoc); ctx.lineTo(x0 + maxWidth, yPoc); ctx.stroke();
              }
              const yTop = vpr.series.priceToCoordinate(profile.low + (profile.hi + 1) * profile.size);
              const yBot = vpr.series.priceToCoordinate(profile.low + profile.lo * profile.size);
              if (yTop !== null && yBot !== null) {
                ctx.fillStyle = 'rgba(140,180,255,0.95)'; ctx.font = '11px ui-monospace, Menlo, monospace'; ctx.textBaseline = 'bottom';
                const net = profile.delta.reduce((s, v) => s + v, 0);
                ctx.fillText(`VP ${profile.bars} · POC ${fmt(profile.low + (profile.poc + 0.5) * profile.size)} · VA ${Math.round(EXO.vp.valueArea * 100)} % · Δ ${net >= 0 ? '+' : '−'}${shortQty(Math.abs(net))}`, Math.min(x0, mediaSize.width - 260), Math.max(12, yTop - 3));
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(vpr);

  // VPOC per candle (quantifytools "Time & volume point of control", Show VPOC as: "VPOC with delta indication"):
  // a short line at the candle's most traded row; blue = buyers were the aggressor there, pink = sellers (delta of
  // that row). Orange = the row holds at least EXO.vpoc.threshold of the candle's volume. Red ring = trapped:
  // the candle closed against the side of its VPOC (buy side but close below it, sell side but close above).
  // The time POC (TPOC) needs the time spent per price and is not drawn: the stored trades are 5-minute buckets.
  const vpoc = {
    chart: null, series: null, requestUpdate: null, visible: false,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            const data = model && model.footprint;
            if (!vpoc.visible || !vpoc.chart || !data || !data.bars || !data.bars.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = vpoc.chart.timeScale();
              const barW = barPixels(scale, mediaSize.width);
              const half = Math.max(2, barW * 0.45);
              for (const bar of data.bars) {
                const x = scale.timeToCoordinate(local(bar.time));
                if (x === null || x < -half || x > mediaSize.width + half) continue;
                const row = bar.levels.find(level => level[0] === bar.poc);
                if (!row || !(bar.total > 0)) continue;
                const share = (row[1] + row[2]) / bar.total;
                const buySide = row[2] >= row[1];
                const y = vpoc.series.priceToCoordinate(bar.poc + data.step / 2);
                if (y === null) continue;
                const exceeded = share >= EXO.vpoc.threshold;
                ctx.strokeStyle = exceeded ? EXO.vpoc.exceeded : buySide ? EXO.vpoc.buy : EXO.vpoc.sell;
                ctx.lineWidth = exceeded ? 3 : 2;
                ctx.beginPath(); ctx.moveTo(x - half, y); ctx.lineTo(x + half, y); ctx.stroke();
                const candle = fp.byTime.get(bar.time);
                const midPrice = bar.poc + data.step / 2;
                if (candle && candle !== model.candles[model.candles.length - 1] && (buySide ? candle.close < midPrice : candle.close > midPrice)) {
                  ctx.beginPath(); ctx.arc(x + half + 3, y, 3, 0, Math.PI * 2);
                  ctx.lineWidth = 1.5; ctx.strokeStyle = EXO.vpoc.trapped; ctx.stroke();
                }
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(vpoc);

  // Real liquidations (issue #162): Binance forceOrder and Bybit allLiquidation from TIM's S12 record.
  // A triangle at the event's time and price: pointing down and red when a long was liquidated (forced
  // sell), up and green for a short (forced buy); Bybit events get a hollow shape. Size by USD against
  // the largest in view, label from 500 k$. Only the largest events of the window are sent (300).
  const LIQEV = { minR: 3, maxR: 14, labelUsd: 500000, pxPer: 10, minCount: 40 };
  const liqev = {
    chart: null, series: null, requestUpdate: null, visible: true,
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.view]; },
    view: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            const data = model && model.liquidations;
            if (!liqev.visible || !liqev.chart || !data || !data.items || !data.items.length || model.candles.length < 2) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const scale = liqev.chart.timeScale();
              const range = scale.getVisibleLogicalRange();
              if (!range) return;
              const barWidth = mediaSize.width / Math.max(1, range.to - range.from);
              const n = model.candles.length;
              const seconds = Math.max(1, model.candles[n - 1].time - model.candles[n - 2].time);
              const first = model.candles[0].time;
              const placed = [];
              for (const item of data.items) {
                const bar = first + Math.floor((item.time - first) / seconds) * seconds;
                const center = scale.timeToCoordinate(local(bar));
                const y = liqev.series.priceToCoordinate(item.price);
                if (center === null || y === null) continue;
                const x = center + ((item.time - bar) / seconds - 0.5) * barWidth;
                if (x < -LIQEV.maxR || x > mediaSize.width + LIQEV.maxR) continue;
                placed.push({ item, x, y });
              }
              placed.sort((a, b) => b.item.usd - a.item.usd);
              const order = placed.slice(0, Math.max(LIQEV.minCount, Math.round(mediaSize.width / LIQEV.pxPer)));
              if (!order.length) return;
              const max = Math.max(1, order[0].item.usd);
              ctx.textAlign = 'center';
              ctx.textBaseline = 'bottom';
              ctx.font = '10px ui-sans-serif, system-ui, sans-serif';
              ctx.lineWidth = 1.4;
              const texts = [];  // amounts never over each other (Uzi 11.12.2026, zoomed out the "6.5M" piled up)
              for (const { item, x, y } of order) {
                const r = Math.max(LIQEV.minR, LIQEV.maxR * Math.sqrt(item.usd / max));
                const long = item.side === 'long';  // long liquidated = forced sell, drawn pointing down
                const dir = long ? 1 : -1;
                ctx.beginPath();
                ctx.moveTo(x, y + dir * r);
                ctx.lineTo(x - r * 0.9, y - dir * r * 0.7);
                ctx.lineTo(x + r * 0.9, y - dir * r * 0.7);
                ctx.closePath();
                ctx.strokeStyle = long ? 'rgba(255,92,88,0.95)' : 'rgba(38,220,150,0.95)';
                ctx.fillStyle = item.venue === 'bybit' ? 'rgba(11,15,22,0.65)' : (long ? 'rgba(239,83,80,0.55)' : 'rgba(38,200,140,0.55)');
                ctx.fill();
                ctx.stroke();
                if (item.usd >= LIQEV.labelUsd) {
                  ctx.fillStyle = '#e8edf5';
                  const usd = item.usd >= 1e6 ? `${(item.usd / 1e6).toFixed(1)}M` : `${Math.round(item.usd / 1e3)}k`;
                  const ty = y - dir * r - 2 * dir - (dir > 0 ? 0 : -12), w = ctx.measureText(usd).width + 2;
                  const box = { x: x - w / 2, y: ty - 11, w, h: 11 };
                  if (!texts.some(b => box.x < b.x + b.w && b.x < box.x + box.w && box.y < b.y + b.h && b.y < box.y + box.h)) {
                    texts.push(box);
                    ctx.fillText(usd, x, ty);
                  }
                }
              }
              ctx.textAlign = 'left';
              ctx.textBaseline = 'middle';
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(liqev);

  // TIM's trades as position boxes, like TradingView's long/short tool (Uzi 30.10.2026): green zone from
  // the entry to the last target, red zone from the entry to the original stop, entry line between them,
  // the other targets as thin lines inside the green zone. Labels on a running or waiting trade: target with
  // distance in %, open P&L at the current price and the reward/risk ratio, stop with distance in %.
  // Closed trades keep a faint box without text (their result sits at the exit dot). The stop TIM moved
  // stays the orange step line drawn above the box, unchanged.
  const PT = EN
    ? { target: 'Target', stop: 'Stop', open: 'Open P&L', rr: 'Reward/Risk', wait: 'Waiting for entry',
        now: 'Market picture', own: 'trend from day EMA20 + 4h EMA50',
        standAt: 'as of', sides: { LONG: 'Long', SHORT: 'Short', NEUTRAL: 'Neutral' },
        untested: 'untested', notStand: "not TIM's stand" }
    : { target: 'Ziel', stop: 'Stop', open: 'Offener G&V', rr: 'Chance/Risiko', wait: 'Wartet auf Einstieg',
        now: 'Lagebild', own: 'Trend aus Tag EMA20 + 4h EMA50',
        standAt: 'Stand', sides: { LONG: 'Long', SHORT: 'Short', NEUTRAL: 'Neutral' },
        untested: 'ungetestet', notStand: 'nicht TIMs Stand' };
  // Paper trade labels name paper, market and the journal's timeframe (B2); a timeframe already in the label is not doubled.
  function paperPlanName(plan) {
    // Runde 4: a narrow chart keeps only the word paper and the plan's name.
    if (narrow()) return `${EN ? 'Paper' : 'Papier'} ${plan.label}`;
    const tf = plan.timeframe && !String(plan.label || '').toLowerCase().includes(String(plan.timeframe).toLowerCase()) ? ` (${plan.timeframe})` : '';
    return `${EN ? 'Paper' : 'Papier'} · BTC · ${plan.label}${tf}`;
  }
  const num = (v, digits) => EN ? v.toFixed(digits) : v.toFixed(digits).replace('.', ',');
  const signed = (v, digits) => (v > 0 ? '+' : v < 0 ? '−' : '') + num(Math.abs(v), digits);
  function positionGeometry(plan) {
    const targets = plan.targets || [];
    if (!targets.length || plan.entry == null || plan.stop == null) return null;
    const long = plan.direction === 'LONG';
    const target = long ? Math.max(...targets) : Math.min(...targets);
    const risk = Math.abs(plan.entry - plan.stop);
    const reward = Math.abs(target - plan.entry);
    return { long, target, rr: risk > 0 ? reward / risk : null,
             targetPct: (target - plan.entry) / plan.entry * 100, stopPct: (plan.stop - plan.entry) / plan.entry * 100 };
  }
  function openResult(plan, price) {
    const long = plan.direction === 'LONG';
    const move = long ? price - plan.entry : plan.entry - price;
    const risk = Math.abs(plan.entry - plan.stop);
    return { pct: move / plan.entry * 100, r: risk > 0 ? move / risk : null };
  }
  // One label box; `placed` holds the boxes already drawn this frame, a label that would cover one moves
  // down (or up at the bottom edge) until it is free, so two trades close together stay readable.
  function label(ctx, text, x, y, fill, size, placed) {
    ctx.font = '11px ui-sans-serif, system-ui, sans-serif';
    const lines = String(text).split('\n');
    const width = Math.max(...lines.map(line => ctx.measureText(line).width)) + 10;
    const height = 15 * lines.length + 3;
    const left = Math.max(2, Math.min(x, size.width - width - 2));
    const hits = top => placed.some(b => left < b.x + b.w && b.x < left + width && top < b.y + b.h && b.y < top + height);
    for (let step = 0, start = y; step < 8 && hits(y); step++) {
      const blocker = placed.find(b => left < b.x + b.w && b.x < left + width && y < b.y + b.h && b.y < y + height);
      y = start > size.height / 2 ? blocker.y - height - 2 : blocker.y + blocker.h + 2;
    }
    placed.push({ x: left, y, w: width, h: height });
    ctx.fillStyle = fill;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(left, y, width, height, 3); else ctx.rect(left, y, width, height);
    ctx.fill();
    ctx.fillStyle = '#ffffff';
    ctx.textBaseline = 'top';
    lines.forEach((line, i) => ctx.fillText(line, left + 5, y + 3 + 15 * i));
    return height;
  }
  const positions = {
    chart: null, series: null, requestUpdate: null, groups: new Set(),
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.boxView, this.labelView]; },
    // Box corners in pixels for every plan in view (null: hidden or outside).
    place(plan, mediaSize) {
      if (!this.groups.has(plan.group)) return null;
      const g = positionGeometry(plan);
      if (!g) return null;
      const scale = this.chart.timeScale();
      let x1 = scale.timeToCoordinate(local(plan.t1));
      let x2 = scale.timeToCoordinate(local(plan.t2));
      if (x1 === null || x2 === null) return null;
      if (plan.status !== 'CLOSED') {
        // A trade that still runs or waits reaches a few bars into the free space on the right, as on TradingView.
        const range = scale.getVisibleLogicalRange();
        const bar = range ? mediaSize.width / Math.max(1, range.to - range.from) : 6;
        x2 += 6 * bar;
      }
      x2 = Math.max(x2, x1 + 4);
      if (x2 < 0 || x1 > mediaSize.width) return null;
      const y = price => this.series.priceToCoordinate(price);
      const yEntry = y(plan.entry), yTarget = y(g.target), yStop = y(plan.stop);
      if (yEntry === null || yTarget === null || yStop === null) return null;
      return { g, x1, x2, yEntry, yTarget, yStop, y };
    },
    boxView: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            if (!positions.chart || !model || !model.plans || !model.plans.length) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              for (const plan of model.plans) {
                const p = positions.place(plan, mediaSize);
                if (!p) continue;
                const closed = plan.status === 'CLOSED';
                const waiting = plan.status === 'OPEN';
                const alpha = closed ? 0.10 : waiting ? 0.12 : 0.22;
                const width = p.x2 - p.x1;
                ctx.fillStyle = `rgba(38,166,154,${alpha})`;
                ctx.fillRect(p.x1, Math.min(p.yEntry, p.yTarget), width, Math.abs(p.yTarget - p.yEntry));
                ctx.fillStyle = `rgba(239,83,80,${alpha})`;
                ctx.fillRect(p.x1, Math.min(p.yEntry, p.yStop), width, Math.abs(p.yStop - p.yEntry));
                ctx.lineWidth = 1;
                ctx.setLineDash(waiting ? [4, 3] : []);
                ctx.strokeStyle = `rgba(38,166,154,${closed ? 0.35 : 0.8})`;
                ctx.strokeRect(p.x1 + 0.5, Math.min(p.yEntry, p.yTarget) + 0.5, width - 1, Math.abs(p.yTarget - p.yEntry));
                ctx.strokeStyle = `rgba(239,83,80,${closed ? 0.35 : 0.8})`;
                ctx.strokeRect(p.x1 + 0.5, Math.min(p.yEntry, p.yStop) + 0.5, width - 1, Math.abs(p.yStop - p.yEntry));
                // Targets before the last one: thin dotted lines inside the green zone.
                ctx.setLineDash([2, 3]);
                ctx.strokeStyle = `rgba(53,211,154,${closed ? 0.35 : 0.75})`;
                for (const value of plan.targets || []) {
                  if (value === p.g.target) continue;
                  const yt = p.y(value);
                  if (yt === null) continue;
                  ctx.beginPath(); ctx.moveTo(p.x1, Math.round(yt) + 0.5); ctx.lineTo(p.x2, Math.round(yt) + 0.5); ctx.stroke();
                }
                // Entry line: grey across the box (the blue line series with the axis label lies on top while it runs).
                ctx.setLineDash(waiting ? [4, 3] : []);
                ctx.strokeStyle = closed ? 'rgba(195,202,214,0.45)' : 'rgba(195,202,214,0.9)';
                ctx.lineWidth = closed ? 1 : 1.5;
                ctx.beginPath(); ctx.moveTo(p.x1, Math.round(p.yEntry) + 0.5); ctx.lineTo(p.x2, Math.round(p.yEntry) + 0.5); ctx.stroke();
                ctx.setLineDash([]);
              }
            });
          },
        };
      },
    },
    labelView: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            const picture = model && model.market_picture;
            if (!positions.chart || !model || !model.plans || !(model.plans.length || picture)) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const placed = [];
              // Paper pause: no open trade is drawn, the current verdict stands in its place (Uzi 24.12.2026).
              if (picture && positions.groups.has('plans_lagebild')) {
                const when = picture.when || (EN ? 'time unknown' : 'Zeit unbekannt');
                // Runde 4 (27.12.2026, 390 px phone): exactly two short lines, and no "Stand" in front, so it never
                // reads like TIM's stand.
                const lines = narrow() ? [`${PT.now} ${picture.market || 'BTC'}: ${PT.sides[picture.side]}, ${PT.untested}`, `${PT.notStand} · ${when}`]
                  : [`${PT.now} · ${picture.market || 'BTC'} · ${PT.sides[picture.side]}`, PT.own];
                if (!narrow()) {
                  const stamp = `${PT.standAt} ${when} Berlin`;
                  const trust = `${PT.untested} · ${PT.notStand}`;
                  const last = `${stamp} · ${trust}`;
                  if (last.length > 50) lines.push(stamp, trust);
                  else lines.push(last);
                }
                label(ctx, lines.join('\n'), 0, mediaSize.height - (15 * lines.length + 3), 'rgba(70,80,98,0.95)', mediaSize, placed);
              }
              // Newest trade first: its labels get the free spots.
              for (const plan of [...model.plans].reverse()) {
                if (plan.status === 'CLOSED') continue;
                const p = positions.place(plan, mediaSize);
                if (!p || p.x2 - Math.max(0, p.x1) < 40) continue;
                const g = p.g;
                const x = Math.max(0, p.x1);
                const name = `${paperPlanName(plan)} · ${g.long ? 'Long' : 'Short'}`;
                const top = Math.min(p.yTarget, p.yStop), bottom = Math.max(p.yTarget, p.yStop);
                const targetText = `${name} · ${PT.target}: ${fmt(g.target)} (${signed(g.targetPct, 2)} %)`;
                const stopText = `${PT.stop}: ${fmt(plan.stop)} (${signed(g.stopPct, 2)} %)`;
                const green = 'rgba(16,128,110,0.95)', red = 'rgba(190,52,58,0.95)';
                const [aboveText, aboveFill, belowText, belowFill] = g.long
                  ? [targetText, green, stopText, red] : [stopText, red, targetText, green];
                label(ctx, aboveText, x, Math.max(2, top - 20), aboveFill, mediaSize, placed);
                label(ctx, belowText, x, Math.min(mediaSize.height - 20, bottom + 3), belowFill, mediaSize, placed);
                const rr = g.rr == null ? '–' : num(g.rr, 2);
                let middle;
                if (plan.status === 'OPEN') middle = `${PT.wait} · ${PT.rr}: ${rr}`;
                else {
                  const res = openResult(plan, model.last);
                  middle = `${PT.open}: ${signed(res.pct, 2)} %${res.r == null ? '' : ` (${signed(res.r, 2)} R)`}\n${PT.rr}: ${rr}`;
                }
                // Below the entry line on a long, above it on a short: inside the red zone, as on TradingView.
                const h = middle.includes('\n') ? 33 : 18;
                const yMid = g.long ? p.yEntry + 4 : p.yEntry - h - 4;
                const res = plan.status === 'FILLED' ? openResult(plan, model.last) : null;
                label(ctx, middle, x + 4, yMid, res && res.pct < 0 ? 'rgba(150,40,48,0.95)' : res ? 'rgba(16,128,110,0.95)' : 'rgba(70,80,98,0.95)', mediaSize, placed);
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(positions);

  // TIM reading overlay (Uzi 23.11.2026: "AI overlay chart"): boxes with a title and a short text, each tied by a thin
  // line to the candle or level it explains, the key levels as dashed lines and the thin zone as a band. Data from the
  // server (chart_reading.overlay, both languages; the public view sends it only after login). Layer "reading" shows
  // the English text, "reading_de" the German one; with both on, the page language wins.
  const READ_TONE = { buy: '#5b8cff', sell: '#ff6b6b', warn: '#ffc53d', flat: '#9aa4b2', level: '#3ddc97', now: '#e6e9ef', wall: '#b18cff' };
  function wrapText(ctx, text, width) {
    const out = [];
    let line = '';
    for (const word of String(text).split(/\s+/)) {
      const next = line ? line + ' ' + word : word;
      if (line && ctx.measureText(next).width > width) { out.push(line); line = word; } else line = next;
    }
    if (line) out.push(line);
    return out.slice(0, 4);
  }
  const reading = {
    chart: null, series: null, requestUpdate: null, groups: new Set(),
    attached(param) { this.chart = param.chart; this.series = param.series; this.requestUpdate = param.requestUpdate; },
    detached() { this.chart = null; this.series = null; },
    updateAllViews() {},
    autoscaleInfo() { return null; },
    paneViews() { return [this.backView, this.boxView]; },
    data() {
      if (!model || !model.reading) return null;
      const en = this.groups.has('reading'), de = this.groups.has('reading_de');
      if (!en && !de) return null;
      return model.reading[(en && de) ? (EN ? 'en' : 'de') : (en ? 'en' : 'de')] || null;
    },
    backView: {
      zOrder() { return 'bottom'; },
      renderer() {
        return {
          draw(target) {
            const data = reading.data();
            if (!reading.chart || !data) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const y = p => reading.series.priceToCoordinate(p);
              const xFrom = reading.chart.timeScale().timeToCoordinate(local(data.from));
              const left = xFrom === null ? 0 : Math.max(0, xFrom);
              if (data.thin) {
                const top = y(data.thin.high), bottom = y(data.thin.low);
                if (top !== null && bottom !== null) {
                  ctx.fillStyle = 'rgba(255,107,107,0.13)';
                  ctx.fillRect(left, top, mediaSize.width - left, bottom - top);
                }
              }
              ctx.lineWidth = 1.5;
              for (const line of data.lines || []) {
                const ly = y(line.price);
                if (ly === null) continue;
                ctx.strokeStyle = READ_TONE[line.tone] || READ_TONE.flat;
                ctx.setLineDash(line.tone === 'wall' ? [] : [8, 6]);
                ctx.beginPath(); ctx.moveTo(left, Math.round(ly) + 0.5); ctx.lineTo(mediaSize.width, Math.round(ly) + 0.5); ctx.stroke();
              }
              ctx.setLineDash([]);
            });
          },
        };
      },
    },
    boxView: {
      zOrder() { return 'top'; },
      renderer() {
        return {
          draw(target) {
            const data = reading.data();
            if (!reading.chart || !data) return;
            target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
              const W = mediaSize.width, H = mediaSize.height;
              const small = W < 600;
              const maxW = small ? Math.min(190, W * 0.6) : 250;
              const titleFont = `600 ${small ? 11 : 13}px ui-sans-serif, system-ui, sans-serif`;
              const textFont = `${small ? 10 : 12}px ui-sans-serif, system-ui, sans-serif`;
              const lh = small ? 13 : 16;
              const placed = [];
              ctx.font = textFont;
              ctx.fillStyle = 'rgba(230,233,239,0.75)';
              ctx.textBaseline = 'top';
              ctx.fillText(data.head, 8, 6);
              placed.push({ x: 0, y: 0, w: ctx.measureText(data.head).width + 16, h: 22 });
              const scale = reading.chart.timeScale();
              // Candles in view are obstacles too: a box goes beside the bars, never on top of them.
              const range = scale.getVisibleLogicalRange();
              const bar = range ? W / Math.max(1, range.to - range.from) : 6;
              const avoid = [];
              if (bar >= 4) {
                for (const c of model.candles) {
                  const cx = scale.timeToCoordinate(local(c.time));
                  if (cx === null || cx < -bar || cx > W + bar) continue;
                  const top = reading.series.priceToCoordinate(c.high), bottom = reading.series.priceToCoordinate(c.low);
                  if (top === null || bottom === null) continue;
                  avoid.push({ x: cx - bar * 0.45, y: top, w: bar * 0.9, h: Math.max(2, bottom - top) });
                }
              }
              const drawn = [];
              for (const box of data.boxes || []) {
                if (box.pin) {  // the big picture (Uzi 24.11.2026): top left under the head line, no leader line
                  ctx.font = titleFont;
                  const titleW = ctx.measureText(box.title).width;
                  ctx.font = textFont;
                  const lines = wrapText(ctx, box.text, maxW);
                  const w = Math.min(maxW, Math.max(titleW, ...lines.map(l => ctx.measureText(l).width))) + 16;
                  const h = lh + 6 + lines.length * lh + 8;
                  placed.push({ x: 8, y: 26, w, h });
                  drawn.push({ box, lines, bx: 8, by: 26, w, h, ax: null, ay: null, color: READ_TONE[box.tone] || READ_TONE.flat });
                  continue;
                }
                const ay = reading.series.priceToCoordinate(box.price);
                if (ay === null || ay < 0 || ay > H) continue;
                let ax = box.time == null ? W - 70 : scale.timeToCoordinate(local(box.time));
                if (ax === null || ax < 0 || ax > W) continue;
                ctx.font = titleFont;
                const titleW = ctx.measureText(box.title).width;
                ctx.font = textFont;
                const lines = wrapText(ctx, box.text, maxW);
                const w = Math.min(maxW, Math.max(titleW, ...lines.map(l => ctx.measureText(l).width))) + 16;
                const h = lh + 6 + lines.length * lh + 8;
                const gap = small ? 18 : 34;
                const spots = box.time == null
                  ? [[ax - w - gap, ay - h - 6], [ax - w - gap, ay + 6], [ax - 2 * w - gap, ay - h / 2], [W * 0.05, ay - h - 6], [W * 0.05, ay + 6]]
                  : [[ax - w - gap, ay - h - gap], [ax + gap, ay - h - gap], [ax - w - gap, ay + gap], [ax + gap, ay + gap],
                     [ax - w / 2, ay - h - 2 * gap], [ax - w / 2, ay + 2 * gap], [ax - w - 2 * gap, ay - h / 2], [ax + 2 * gap, ay - h / 2]];
                const inside = ([x, yy]) => x >= 2 && yy >= 2 && x + w <= W - 2 && yy + h <= H - 2 &&
                  !placed.some(b => x < b.x + b.w + 4 && b.x < x + w + 4 && yy < b.y + b.h + 4 && b.y < yy + h + 4);
                const free = ([x, yy]) => inside([x, yy]) && !avoid.some(b => x < b.x + b.w && b.x < x + w && yy < b.y + b.h && b.y < yy + h);
                let spot = spots.find(free);
                if (!spot) {  // scan the screen in steps for any free place, nearest to the anchor first
                  const tries = [];
                  for (let yy = 4; yy + h < H; yy += 12) for (let x = 4; x + w < W; x += 24) tries.push([x, yy]);
                  tries.sort((a, b) => Math.hypot(a[0] + w / 2 - ax, a[1] + h / 2 - ay) - Math.hypot(b[0] + w / 2 - ax, b[1] + h / 2 - ay));
                  spot = tries.find(free) || spots.find(inside);  // a crowded screen: over the candles rather than not at all
                }
                if (!spot) continue;
                const [bx, by] = spot;
                placed.push({ x: bx, y: by, w, h });
                drawn.push({ box, lines, bx, by, w, h, ax, ay, color: READ_TONE[box.tone] || READ_TONE.flat });
              }
              // All leader lines first, then the boxes: a line never runs across another box's text.
              for (const d of drawn) {
                if (d.ax === null) continue;
                const cx = Math.max(d.bx, Math.min(d.ax, d.bx + d.w)), cy = Math.max(d.by, Math.min(d.ay, d.by + d.h));
                ctx.strokeStyle = d.color; ctx.lineWidth = 1.2;
                ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(d.ax, d.ay); ctx.stroke();
                ctx.fillStyle = d.color;
                ctx.beginPath(); ctx.arc(d.ax, d.ay, 3.5, 0, Math.PI * 2); ctx.fill();
              }
              for (const { box, lines, bx, by, w, h, color } of drawn) {
                ctx.strokeStyle = color;
                ctx.fillStyle = 'rgba(11,15,23,0.92)';
                ctx.beginPath();
                if (ctx.roundRect) ctx.roundRect(bx, by, w, h, 5); else ctx.rect(bx, by, w, h);
                ctx.fill();
                ctx.lineWidth = 1.5; ctx.stroke();
                ctx.textBaseline = 'top';
                ctx.font = titleFont; ctx.fillStyle = color;
                ctx.fillText(box.title, bx + 8, by + 5);
                ctx.font = textFont; ctx.fillStyle = '#e6e9ef';
                lines.forEach((l, i) => ctx.fillText(l, bx + 8, by + 5 + lh + 3 + i * lh));
              }
            });
          },
        };
      },
    },
  };
  candles.attachPrimitive(reading);

  // Layers added after a visitor saved a choice (e.g. TIM's plans, footprint) start visible: only keys the
  // visitor has seen before can be hidden by a saved choice. Saves from before this list existed knew
  // neither the plans nor volume profile and footprint.
  const KNOWN = 'tim-chart-layers-known-v1' + PANE + SPACE;
  const LEGACY_NEW = ['vp', 'fp'];
  const PLANS_V2 = 'tim-chart-plans-v2' + PANE + SPACE;
  const OLD_PLANS = ['plans_short', 'plans_mid', 'plans_long', 'plans_old'];
  const NEW_PLANS = ['plans_lagebild', 'plans_gehirn'];
  function shownGroups() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORE) || 'null');
      if (Array.isArray(saved)) {
        const known = new Set(JSON.parse(localStorage.getItem(KNOWN) || '[]'));
        const groups = new Set(saved);
        for (const key of (model ? model.default_groups : [])) if (!known.has(key) && known.size) groups.add(key);
        // VWAP became a default layer together with its bands (Beirat 29.10.2026): switch the line on with them once.
        if (known.size && !known.has('vwap_bands') && groups.has('vwap_bands')) groups.add('vwap');
        if (!known.size) for (const key of (model ? model.default_groups : [])) if (key.startsWith('plans_') || LEGACY_NEW.includes(key)) groups.add(key);
        // Uzi 15.12.2026: the old rule plans leave the chart once (they keep counting in the background); Lagebild and
        // KI-Gehirn take their place. A visitor can tick the old ones on again afterwards.
        if (!localStorage.getItem(PLANS_V2)) {
          for (const key of OLD_PLANS) groups.delete(key);
          for (const key of NEW_PLANS) groups.add(key);
          localStorage.setItem(STORE, JSON.stringify([...groups]));
          localStorage.setItem(PLANS_V2, '1');
        }
        return groups;
      }
    } catch (error) { /* private window: defaults */ }
    if (!model) return new Set();
    // First visit (nothing saved): the page's own layout if it has one, else the TIM overview, not every default layer.
    const all = new Set(Object.keys(model.groups));
    const fixed = START_LAYOUT && !PANE ? findLayout(START_LAYOUT) : null;
    if (fixed && fixed.groups) return new Set((fixed.clean ? fixed.groups : BASE.concat(fixed.groups)).filter(key => all.has(key)));
    return new Set(['overview'].filter(key => all.has(key)));
  }
  function saveGroups(groups) {
    try {
      localStorage.setItem(STORE, JSON.stringify([...groups]));
      localStorage.setItem(PLANS_V2, '1');  // a choice saved from now on already knows the new plan layers: never migrated again
      if (model) localStorage.setItem(KNOWN, JSON.stringify(Object.keys(model.groups)));
    } catch (error) { /* ignore */ }
  }

  // Layouts (Uzi 09.11.2026: indicators only sorted in named layouts, like a workspace). A layout names the
  // layers and, if it wants, coin, timeframe and spot/perp. TIM's layouts ship with the page; own layouts
  // live in this browser only (localStorage), like the ticks before.
  const LAYOUT_STORE = 'tim-chart-layouts-v1';
  const LAYOUT_ACTIVE = 'tim-chart-layout-active-v1' + PANE + SPACE;
  const layoutBox = document.getElementById('tc-live-layouts' + PANE);
  const L = EN
    ? { label: 'Layout', tim: 'TIM layouts (each with levels and structure)', own: 'My layouts', changed: 'changed, not saved', save: 'Save as…', rename: 'Rename', remove: 'Delete',
        ask: 'Name of the layout:', taken: 'This name belongs to a TIM layout.', confirm: name => `Delete layout "${name}"?`,
        fpDelta: 'Footprint: delta bars', fpCells: 'Footprint: bid × ask', fpProfile: 'Footprint: profile', other: 'Other', footprint: 'Footprint', tpo: 'TPO', vp: 'Volume profile',
        overview: 'TIM overview (start)', start: 'Start', byTime: 'By timeframe', byTopic: 'By topic', more: 'More (combined views)',
        quarter: '15 minutes: who is pushing', hour: '1 hour: today', four: '4 hours: this week', daily: 'Day: month and quarter', auction: 'Auction', elliott: 'Elliott wave', monkey: 'Monkey Bands (BTC)',
        standard: 'TIM standard (all default layers)', read: 'Read (few layers, start)', pro: 'Orderflow Pro (BTC 15m perp)', orderflow: 'Orderflow', profile: 'Profiles (VP, TPO)', levels: 'Levels',
        vwap: 'VWAP', structure: 'Structure', positioning: 'Positioning', macro: 'Macro', trades: "TIM's trades",
        exo: 'Exo workspace: VWAP, bubbles, OI, CVD', exoVp: 'Exo profile: VP range, VPOC', exoTpo: 'Exo TPO: sessions and profiles', usdtd: 'USDT.D (dominance)', gammaZones: 'Gamma zones (BTC 30m): zones, reaction, no signal', desk: 'Market read (BTC 1h): day profiles, naked POCs, CVD, OI', ai: 'TIM AI overlay (BTC 30m): reading in boxes, no signal', tape: 'Tape & order book (BTC 1m perp): big orders, live book', mine: 'My trading (BTC 15m): zones, big orders, order book', nasdaq: 'Nasdaq (5m): levels, volume, buying vs. selling estimated, no gamma yet', order: 'My order (BTC 30m): auction, TPO, volume profile, VWAP, order flow', gex: 'Options (BTC 1h): open interest, model GEX, volume per strike, no signal' }
    : { label: 'Layout', tim: 'TIM-Layouts (immer mit Level und Struktur)', own: 'Eigene Layouts', changed: 'geändert, nicht gespeichert', save: 'Speichern unter…', rename: 'Umbenennen', remove: 'Löschen',
        ask: 'Name des Layouts:', taken: 'Dieser Name gehört zu einem TIM-Layout.', confirm: name => `Layout "${name}" löschen?`,
        fpDelta: 'Footprint: Delta-Balken', fpCells: 'Footprint: Bid × Ask', fpProfile: 'Footprint: Profil', other: 'Sonstiges', footprint: 'Footprint', tpo: 'TPO', vp: 'Volume Profile',
        overview: 'TIM Gesamtbild (Start)', start: 'Start', byTime: 'Nach Zeit', byTopic: 'Nach Thema', more: 'Mehr (gemischte Ansichten)',
        quarter: '15 Minuten: wer drückt', hour: '1 Stunde: heute', four: '4 Stunden: diese Woche', daily: 'Tag: Monat und Quartal', auction: 'Auktion', elliott: 'Elliott Wave', monkey: 'Monkey Bands (BTC)',
        standard: 'TIM Standard (alle Standard-Ebenen)', read: 'Lesen (wenige Ebenen, Start)', pro: 'Orderflow Pro (BTC 15m Perp)', orderflow: 'Orderflow', profile: 'Profile (VP, TPO)', levels: 'Level',
        vwap: 'VWAP', structure: 'Struktur', positioning: 'Positionierung', macro: 'Makro', trades: 'TIMs Trades',
        exo: 'Exo-Workspace: VWAP, Bubbles, OI, CVD', exoVp: 'Exo-Profil: VP-Range, VPOC', exoTpo: 'Exo-TPO: Sessions und Profile', usdtd: 'USDT.D (Dominanz)', gammaZones: 'Gamma-Zonen (BTC 30m): Zonen, Reaktion, kein Signal', desk: 'Markt-Read (BTC 1h): Tagesprofile, nackte POCs, CVD, OI', ai: 'TIM-KI-Deutung (BTC 30m): Erklärung in Kästen, kein Signal', tape: 'Tape & Orderbuch (BTC 1m Perp): Großorders, Orderbuch live', mine: 'Mein Trading (BTC 15m): Zonen, Großorders, Orderbuch', nasdaq: 'Nasdaq (5m): Level, Volumen, Kauf/Verkauf geschätzt, Gamma fehlt noch', order: 'Meine Reihenfolge (BTC 30m): Auktion, TPO, Volume Profile, VWAP, Orderflow', gex: 'Optionen (BTC 1h): Bestand, Modell-GEX, Volumen je Preisstufe, kein Signal' };
  // Every layer belongs to exactly one category (Uzi 09.11.2026: each layout a category); a category is a
  // layout of its own, and the ticks under "edit layout" are sorted the same way.
  const CATEGORIES = [
    { name: L.orderflow, groups: ['fp', 'bubbles', 'bubbles_exo', 'absorb', 'tape', 'depth', 'monkey', 'vpoc', 'delta', 'cvd'] },
    { name: L.profile, groups: ['vp', 'vp_range', 'tpo', 'tpo_month', 'naked', 'running'] },
    { name: L.levels, groups: ['day', 'week', 'month', 'quarter', 'year', 'session', 'ib', 'monday'] },
    { name: L.vwap, groups: ['vwap', 'vwap_bands'] },
    { name: L.structure, groups: ['structure', 'trend', 'fib', 'elliott'] },
    { name: L.positioning, groups: ['oi', 'funding', 'premium', 'liq', 'liqev', 'gamma', 'gamma_ob', 'gex'] },
    { name: L.macro, groups: ['dominance', 'macro'] },
    { name: L.trades, groups: ['plans_lagebild', 'plans_gehirn', 'plans_short', 'plans_mid', 'plans_long', 'plans_old', 'reading', 'reading_de', 'overview'] },
    { name: L.usdtd, groups: ['usdtd_swing', 'usdtd_sr', 'usdtd_ema'] },
  ];
  // The layouts are working views (Uzi 09.11.2026: one click for everything orderflow, TPO, footprint or
  // volume profile needs, and the levels and the structure in every one of them): BASE joins each layout.
  // groups: null = the server's default layers. fp: footprint style the layout sets (Orderflow Pro: profile,
  // Uzi 10.11.2026 "footprint im OF Pro als Profil"); without fp a TIM layout shows bid × ask.
  const BASE = ['day', 'week', 'month', 'naked', 'structure', 'trend'];
  // Lesen (Hermes 17.11.2026: 21 of 35 layers were on at the first visit): the base levels, sessions, VWAP and
  // TIM's mid-term plans, about nine layers. The start until 27.12.2026, now the overview is; "TIM Standard" keeps every default layer.
  const READ = ['vwap', 'plans_lagebild', 'plans_gehirn'];  // Uzi 15.12.2026: Lagebild and KI-Gehirn instead of the old 1h rule
  const INTRADAY = ['1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h'];  // where day profiles and trades exist
  const SHOW_MIXED = false;  // the menu lists the mixed layouts (those without a part) only while one of them is on
  const TIM_LAYOUTS = [
    // TIM overview (Uzi 27.12.2026: so many indicators and layouts, "keine einheitliche Ansicht von TIM"): the start.
    // Only the zones where several layers agree and one line per layer above the chart.
    { id: 'tim:overview', name: L.overview, part: 'start', clean: true, groups: ['overview'] },
    // One view per timeframe (Uzi 28.12.2026: "eine 4 Stunden, 1 Stunden und eine Tagesansicht ... mit den richtigen
    // Indikatoren und der richtigen Sichtweise"): the overview looks at the day, the week or month and quarter, and only
    // what helps at that distance joins it. Structure and wave count on 4h and day, order flow in every one of them (Uzi
    // 28.12.2026: "Volume Bubbles ... und Order Flow allgemein fehlt mir"). 15m is for the timing: who is pushing right now.
    // TIM keeps the single trades for 14 days: no bubbles on the day chart, they would lie on 14 candles.
    { id: 'tim:quarter', name: L.quarter, part: 'byTime', tf: '15m', market: 'perp', clean: true, groups: ['overview', 'bubbles', 'absorb', 'liqev', 'macro', 'delta', 'cvd', 'oi'] },
    { id: 'tim:hour', name: L.hour, part: 'byTime', tf: '1h', clean: true, groups: ['overview', 'vp', 'bubbles', 'liqev', 'macro', 'delta', 'cvd', 'oi'] },
    { id: 'tim:four', name: L.four, part: 'byTime', tf: '4h', clean: true, groups: ['overview', 'structure', 'elliott', 'bubbles', 'macro', 'delta', 'cvd', 'oi'] },
    { id: 'tim:daily', name: L.daily, part: 'byTime', tf: '1d', clean: true, groups: ['overview', 'structure', 'elliott', 'macro', 'delta', 'oi', 'funding'] },
    // One view per topic, in his order of reading (Uzi 28.12.2026: "ein Layout für Auction, eins für TPO, eins für Footprint"):
    // clean, only the topic itself. only: the timeframes the topic exists on; elsewhere the view goes to its tf.
    { id: 'tim:auction', name: L.auction, part: 'byTopic', tf: '30m', only: INTRADAY, clean: true, groups: ['day', 'week', 'session', 'ib', 'monday'] },
    { id: 'tim:tpo', name: L.tpo, part: 'byTopic', tf: '30m', only: INTRADAY, clean: true, groups: ['tpo', 'tpo_month'] },
    { id: 'tim:vp', name: L.vp, part: 'byTopic', tf: '30m', only: INTRADAY, clean: true, groups: ['vp', 'running', 'naked'] },
    { id: 'tim:vwap', name: L.vwap, part: 'byTopic', clean: true, groups: ['vwap', 'vwap_bands'] },
    { id: 'tim:orderflow', name: L.orderflow, part: 'byTopic', tf: '15m', only: INTRADAY, market: 'perp', clean: true, groups: ['bubbles', 'absorb', 'delta', 'cvd', 'oi', 'liqev'] },
    { id: 'tim:footprint', name: L.footprint, part: 'byTopic', tf: '30m', only: INTRADAY, market: 'perp', fp: 'delta', clean: true, view: 40, groups: ['fp', 'bubbles', 'delta', 'oi'] },
    // Monkey Bands (Uzi 28.12.2026: "den möchte ich auf jeden Fall bei TIM nutzen"): BTC 1h like his MMT chart.
    { id: 'tim:monkey', name: L.monkey, part: 'byTopic', symbol: 'BTCUSDT', tf: '1h', clean: true, groups: ['monkey'] },
    { id: 'tim:elliott', name: L.elliott, part: 'byTopic', tf: '4h', only: ['1h', '4h', '1d'], clean: true, groups: ['elliott'] },
    { id: 'tim:structure', name: L.structure, part: 'byTopic', clean: true, groups: ['structure', 'trend'] },
    // GEX (Uzi 22.12.2026: "gex als eigenes layout"): only options. The GEX bars per strike at the right edge, the gamma
    // lines (flip, walls, max pain, expected move) and the zones confirmed by an order book wall. Display, no signal.
    { id: 'tim:gex', name: L.gex, part: 'byTopic', symbol: 'BTCUSDT', tf: '1h', market: 'perp', clean: true, groups: ['gex', 'gamma', 'gamma_ob'] },
    { id: 'tim:positioning', name: L.positioning, part: 'byTopic', clean: true, groups: ['oi', 'funding', 'premium', 'liq', 'liqev'] },
    { id: 'tim:macro', name: L.macro, part: 'byTopic', clean: true, groups: ['dominance', 'macro', 'quarter', 'year'] },
    // Everything below mixes several topics. Not in the menu since 28.12.2026 (Uzi: "aufräumen"), nothing is deleted: a saved
    // choice, the pages /desk and /reading and "Reset lines" still use them. SHOW_MIXED = true lists them again.
    { id: 'tim:read', name: L.read, groups: READ },
    { id: 'tim:trades', name: L.trades, groups: ['plans_lagebild', 'plans_gehirn'] },
    { id: 'tim:pro', name: L.pro, symbol: 'BTCUSDT', tf: '15m', market: 'perp', fp: 'profile', groups: ['fp', 'bubbles', 'absorb', 'vp', 'cvd', 'oi'] },
    // The three Exo layouts copy the PDF's workspaces (Uzi 15.11.2026: "1 zu 1"). clean: no TIM base levels, like the PDF.
    { id: 'tim:exo', name: L.exo, symbol: 'BTCUSDT', tf: '15m', market: 'perp', clean: true, groups: ['vwap', 'vwap_bands', 'bubbles_exo', 'liqev', 'oi', 'delta', 'cvd'] },
    { id: 'tim:exovp', name: L.exoVp, symbol: 'BTCUSDT', tf: '15m', market: 'perp', clean: true, fp: 'profile', groups: ['vwap', 'vwap_bands', 'vp_range', 'vpoc', 'bubbles_exo', 'delta'] },
    { id: 'tim:exotpo', name: L.exoTpo, symbol: 'BTCUSDT', tf: '30m', market: 'perp', clean: true, groups: ['tpo', 'session', 'running', 'naked', 'vp'] },
    // USDT.D (Uzi 18.11.2026): own tab, 1h candles, swing marks with values, EMA 20/50, last support/resistance; structure and trend lines from BASE.
    { id: 'tim:usdtd', name: L.usdtd, symbol: 'USDTD', tf: '1h', clean: true, groups: ['structure', 'trend', 'usdtd_swing', 'usdtd_sr', 'usdtd_ema'] },
    // Gamma zones (Uzi 21.11.2026): only what the trade at a gamma zone needs. The yellow bands (confirmed by a standing
    // order book wall) and the thin gamma lines, the day levels as the next targets and delta per candle for the reaction.
    // No bubbles, footprint, structure, week levels or plans: a phone screen stays readable. Display, no signal.
    { id: 'tim:gammazones', name: L.gammaZones, symbol: 'BTCUSDT', tf: '30m', market: 'perp', clean: true, groups: ['gamma_ob', 'gamma', 'gex', 'day', 'delta'] },
    // Market read (Uzi 16.12.2026, after an experienced trader's annotated BTC screens): what a read of price, auction
    // and flow needs on one chart: each day's volume profile (value migrates or overlaps), naked POCs, CVD and OI
    // underneath. The page /desk opens on it; the reading itself sits above the chart. Display, no signal.
    // Uzi 16.12.2026 17:32 ("viel zu unübersichtlich"): clean, only the day profiles, naked POCs, CVD and OI; the
    // levels of the read come from the page as named lines; the last 4 days in view. The rest via the single layers.
    { id: 'tim:desk', name: L.desk, symbol: 'BTCUSDT', tf: '1h', market: 'perp', clean: true, view: 96, groups: ['vp', 'naked', 'cvd', 'oi'] },
    // TIM AI overlay (Uzi 23.11.2026, after his annotated BTC 30m footprint): TIM's reading as boxes with lines on the
    // footprint, plus the levels it talks about. Only a logged-in visitor gets the reading; it explains, it never signals.
    { id: 'tim:ai', name: L.ai, symbol: 'BTCUSDT', tf: '30m', fp: 'delta', clean: true, groups: [EN ? 'reading' : 'reading_de', 'fp', 'gamma', 'delta'] },
    // Tape and order book (Uzi 06.12.2026, an orderflow reel: "genau so ein Chart"): plain candles, big order bubbles,
    // big order zones with count and buy share, the live order book at the right edge and TIM's short plans (entry,
    // stop, target, logged-in only). BTC perp 1m, the shortest view Binance offers. Display, no signal.
    { id: 'tim:tape', name: L.tape, symbol: 'BTCUSDT', tf: '1m', market: 'perp', clean: true, groups: ['bubbles', 'tape', 'depth', 'plans_lagebild', 'plans_gehirn'] },
    // Mein Trading (Uzi 06.12.2026, after comparing all layouts: "perfektes neues Layout, überschaubar für mein
    // Trading"): his way to trade in one view. Day levels and gamma zones as the zones of the day, big order zones and
    // the order book (only important orders) as the trigger, delta per candle for the reaction, TIM's short plans.
    // No footprint, bubbles, VWAP or week levels: a phone screen stays readable. 15m, 4h via the tab. Display, no signal.
    { id: 'tim:mine', name: L.mine, symbol: 'BTCUSDT', tf: '15m', market: 'perp', clean: true, groups: ['day', 'gamma_ob', 'tape', 'depth', 'delta', 'vp_range', 'plans_lagebild', 'plans_gehirn'] },
    // Nasdaq (Uzi 07.12.2026: "nasdaq orderflow optionflow gamma layout"): only what TIM has real data for. Nasdaq-100
    // candles (QQQ via Twelve Data scaled to index points, else Yahoo), day/week levels, sessions with the initial balance,
    // VWAP, the day's volume profile and delta per candle. Profile and delta are an approximation from 1m candles (the chart
    // says so in its notes): no single Nasdaq trades. No options flow or gamma: TIM has no Nasdaq options source yet.
    { id: 'tim:nasdaq', name: L.nasdaq, symbol: 'NDX', tf: '5m', clean: true, groups: ['day', 'week', 'session', 'ib', 'vwap', 'vp', 'delta'] },
    // Meine Reihenfolge (Uzi 22.12.2026: "ATM, TPO, Volume Profile, VWAP, Orderflow, Rhythm, Elliott Wave"): the layers in
    // his order of reading. Auction = day levels with value area and untouched POCs, then the TPO day profile, the volume
    // profile, VWAP with bands, and order flow (big market orders, delta per candle, CVD). Elliott has a view
    // of its own (tim:elliott, from 1h up). Display, no signal.
    { id: 'tim:order', name: L.order, symbol: 'BTCUSDT', tf: '30m', market: 'perp', clean: true, groups: ['day', 'naked', 'tpo', 'vp', 'vwap', 'vwap_bands', 'bubbles', 'delta', 'cvd'] },
    { id: 'tim:standard', name: L.standard, groups: null },
  ];
  function ownLayouts() {
    try {
      const saved = JSON.parse(localStorage.getItem(LAYOUT_STORE) || '[]');
      return Array.isArray(saved) ? saved.filter(item => item && typeof item.name === 'string' && Array.isArray(item.groups)) : [];
    } catch (error) { return []; }
  }
  function storeOwn(list) { try { localStorage.setItem(LAYOUT_STORE, JSON.stringify(list)); } catch (error) { /* ignore */ } }
  // Nothing stored yet: a first visit shows the TIM overview, a visitor with ticks from before the layouts has "changed".
  // Uzi 27.12.2026: whoever still sits on the old start (Lesen) gets the new one, once; every other choice stays.
  const START_V2 = 'tim-chart-start-v2' + PANE + SPACE;
  try {
    if (!SPACE && !localStorage.getItem(START_V2)) {
      if (localStorage.getItem(LAYOUT_ACTIVE) === 'tim:read') { localStorage.removeItem(LAYOUT_ACTIVE); localStorage.removeItem(STORE); }
      localStorage.setItem(START_V2, '1');
    }
  } catch (error) { /* ignore */ }
  function activeLayout() {
    try {
      const id = localStorage.getItem(LAYOUT_ACTIVE);
      if (id === null) return localStorage.getItem(STORE) === null ? (START_LAYOUT && !PANE ? START_LAYOUT : 'tim:overview') : '';
      return id === '-' ? '' : id;
    } catch (error) { return START_LAYOUT && !PANE ? START_LAYOUT : 'tim:overview'; }  // no storage: shownGroups shows the same layers
  }
  function setActiveLayout(id) { try { localStorage.setItem(LAYOUT_ACTIVE, id || '-'); } catch (error) { /* ignore */ } }
  function findLayout(id) {
    if (id.startsWith('own:')) { const own = ownLayouts().find(item => item.name === id.slice(4)); return own ? { ...own, id } : null; }
    return TIM_LAYOUTS.find(item => item.id === id) || null;
  }
  const hasTabs = () => !!root.querySelector('a[data-tf]');  // /desk and /reading show one fixed timeframe
  // In the menu: the views by time only where the timeframe can change; of the mixed ones the one that is on, the page's own
  // layout (the way back on /desk and /reading) and the USDT.D view on the USDT.D tab, which has no other.
  function listed(item, active) {
    if (item.id === active || item.id === START_LAYOUT) return true;
    if (item.part) return item.part !== 'byTime' || hasTabs();
    return SHOW_MIXED || (item.id === 'tim:usdtd' && symbol === 'USDTD');
  }
  // The name of a view by time always fits the candles: a timeframe in the address picks its view (none for it: the
  // overview), without one the saved view brings its own timeframe.
  function matchTimeframe() {
    const here = findLayout(activeLayout());
    if (!here || here.part !== 'byTime' || here.tf === timeframe || !hasTabs()) return;
    if (!PANE && !new URL(location.href).searchParams.has('tf')) { timeframe = host.dataset.tf = here.tf; markTabs(); return; }
    const there = TIM_LAYOUTS.find(item => item.part === 'byTime' && item.tf === timeframe) || findLayout('tim:overview');
    saveGroups(new Set(there.groups)); setActiveLayout(there.id);
  }
  function buildLayouts() {
    if (!layoutBox) return;
    const active = activeLayout();
    layoutBox.textContent = '';
    const caption = document.createElement('label');
    caption.textContent = L.label + ' ';
    const select = document.createElement('select');
    select.id = 'tc-live-layout' + PANE;
    const add = (parent, value, text) => {
      const option = document.createElement('option');
      option.value = value; option.textContent = text; option.selected = value === active;
      parent.append(option);
    };
    if (!findLayout(active)) add(select, '', '– ' + L.changed + ' –');
    for (const part of ['start', 'byTime', 'byTopic', 'more']) {
      const items = TIM_LAYOUTS.filter(item => (item.part || 'more') === part && listed(item, active));
      if (!items.length) continue;
      const group = document.createElement('optgroup'); group.label = L[part];
      for (const item of items) add(group, item.id, item.name);
      select.append(group);
    }
    const own = ownLayouts();
    if (own.length) {
      const mine = document.createElement('optgroup'); mine.label = L.own;
      for (const item of own) add(mine, 'own:' + item.name, item.name);
      select.append(mine);
    }
    select.addEventListener('change', () => { if (select.value) applyLayout(select.value); });
    caption.append(select);
    if (overBox) {  // one click to the start view and to the three timeframe views from any layout
      const quick = EN ? { overview: 'TIM overview', quarter: '15 min', hour: '1 hour', four: '4 hours', daily: 'Day' } : { overview: 'TIM Gesamtbild', quarter: '15 Min', hour: '1 Stunde', four: '4 Stunden', daily: 'Tag' };
      for (const [key, name] of Object.entries(quick)) {
        const node = document.createElement('button'), on = active === 'tim:' + key;
        node.type = 'button'; node.className = 'tc-tab' + (on ? ' tc-tab--active' : ''); node.textContent = name;
        node.setAttribute('aria-pressed', on ? 'true' : 'false');
        node.addEventListener('click', () => applyLayout('tim:' + key));
        layoutBox.append(node);
      }
    }
    layoutBox.append(caption);
    const button = (text, handler, enabled = true) => {
      const node = document.createElement('button');
      node.type = 'button'; node.className = 'tc-tab'; node.textContent = text; node.disabled = !enabled;
      node.addEventListener('click', handler);
      layoutBox.append(node);
    };
    button({ delta: L.fpDelta, profile: L.fpProfile }[fpStyle] || L.fpCells, () => { setFpStyle(FP_STYLES[(FP_STYLES.indexOf(fpStyle) + 1) % FP_STYLES.length]); layoutChanged(); buildLayouts(); });
    button(L.save, saveLayoutAs);
    button(L.rename, renameLayout, active.startsWith('own:'));
    button(L.remove, removeLayout, active.startsWith('own:'));
  }
  // A changed tick leaves the named layout: the menu then says so until the view is saved under a name.
  function layoutChanged() { if (activeLayout()) { setActiveLayout(''); buildLayouts(); } }
  function applyLayout(id) {
    const layout = findLayout(id);
    if (!layout || !model) return;
    const all = new Set(Object.keys(model.groups));
    const wanted = layout.id.startsWith('own:') ? layout.groups : layout.groups ? (layout.clean ? layout.groups : BASE.concat(layout.groups)) : model.default_groups;
    const groups = new Set(wanted.filter(key => all.has(key)));
    const zones = groups.has('overview') && !shownGroups().has('overview');  // the zone names need room at the right edge
    const zoomed = (findLayout(activeLayout()) || {}).view;  // a close-up ends with its layout
    saveGroups(groups);
    setActiveLayout(id);
    if (layout.fp || !layout.id.startsWith('own:')) setFpStyle(layout.fp || 'cells');
    const nextMarket = layout.market && layout.market !== market ? layout.market : null;
    if (nextMarket) { market = nextMarket; try { localStorage.setItem(MARKET_STORE, market); } catch (error) { /* ignore */ } }
    let reload = !!nextMarket;
    if (layout.symbol && layout.symbol !== symbol) {
      if (!PANE) {  // first pane: another coin is another page (the coin tabs are links)
        const url = new URL(location.href);
        url.searchParams.set('symbol', layout.symbol);
        url.searchParams.set('tf', layout.tf || timeframe);
        location.href = url.toString();
        return;
      }
      symbol = layout.symbol; markTabs(); rememberPane(); reload = true;  // second pane: the coin changes in place
    }
    layers.querySelectorAll('input').forEach(node => { node.checked = groups.has(node.value); });
    applyVisibility(groups);
    // The AI overlay explains the last 24 candles: show those, with room for the boxes.
    if (layout.id === 'tim:ai' && model.candles.length) chart.timeScale().setVisibleLogicalRange(viewRange(34));
    else if ((layout.view || zoomed || zones) && model.candles.length) chart.timeScale().setVisibleLogicalRange(viewRange(layout.view || 168));
    buildLayouts();
    const tab = layout.tf && layout.tf !== timeframe && !(layout.only || []).includes(timeframe) ? root.querySelector(`a[data-tf='${layout.tf}']`) : null;
    if (tab) tab.click(); else if (reload) { showMarket(); load(); }
  }
  function askName(preset) {
    const name = (window.prompt(L.ask, preset || '') || '').trim().slice(0, 40);
    if (!name) return '';
    if (TIM_LAYOUTS.some(item => item.name === name)) { window.alert(L.taken); return ''; }
    return name;
  }
  function saveLayoutAs() {
    const active = activeLayout();
    const name = askName(active.startsWith('own:') ? active.slice(4) : '');
    if (!name) return;
    const layout = { name, symbol, tf: timeframe, market, fp: fpStyle, groups: [...shownGroups()] };
    storeOwn(ownLayouts().filter(item => item.name !== name).concat([layout]));
    setActiveLayout('own:' + name);
    buildLayouts();
  }
  function renameLayout() {
    const old = activeLayout().slice(4);
    const name = askName(old);
    if (!name || name === old) return;
    storeOwn(ownLayouts().filter(item => item.name !== name).map(item => (item.name === old ? { ...item, name } : item)));
    setActiveLayout('own:' + name);
    buildLayouts();
  }
  function removeLayout() {
    const name = activeLayout().slice(4);
    if (!window.confirm(L.confirm(name))) return;
    storeOwn(ownLayouts().filter(item => item.name !== name));
    setActiveLayout('');
    buildLayouts();
  }

  function buildLayers() {
    if (!model || layers.dataset.built) return;
    const groups = shownGroups();
    const tick = (parent, key) => {
      const label = document.createElement('label');
      label.className = 'tc-layer tc-layer--' + key;
      const input = document.createElement('input');
      input.type = 'checkbox'; input.value = key; input.checked = groups.has(key);
      input.addEventListener('change', () => {
        const now = new Set([...layers.querySelectorAll('input:checked')].map(node => node.value));
        saveGroups(now); applyVisibility(now); layoutChanged();
      });
      label.append(input, document.createTextNode(' ' + model.groups[key]));
      parent.append(label);
    };
    // One row per category; a layer no category names yet (new on the server) lands under "other".
    const sorted = new Set(CATEGORIES.flatMap(item => item.groups));
    const rest = Object.keys(model.groups).filter(key => !sorted.has(key));
    for (const item of CATEGORIES.concat(rest.length ? [{ name: L.other, groups: rest }] : [])) {
      const keys = item.groups.filter(key => key in model.groups);
      if (!keys.length) continue;
      const row = document.createElement('div'); row.className = 'tc-layercat';
      const title = document.createElement('span'); title.className = 'tc-layercat__name'; title.textContent = item.name;
      row.append(title);
      for (const key of keys) tick(row, key);
      layers.append(row);
    }
    const fixed = document.createElement('div'); fixed.className = 'tc-layercat';  // text, no tick: it cannot be switched off
    const fixedName = document.createElement('span'); fixedName.className = 'tc-layercat__name'; fixedName.textContent = T.emaFixed;
    fixed.append(fixedName); layers.append(fixed);
    layers.dataset.built = '1';
    buildLayouts();
  }

  // TIM's paper plans. A running or waiting plan shows entry (blue, dashed while waiting), stop (red)
  // and targets (green). A closed trade keeps only a short entry line from fill to exit: its stop and
  // targets are history and made the candles unreadable (Uzi 27.10.2026). Arrows mark the fill, a dot the exit.
  function drawPlans(groups) {
    for (const plan of model.plans || []) {
      const long = plan.direction === 'LONG';
      const side = long ? 'Long' : 'Short';
      const waiting = plan.status === 'OPEN';
      const closed = plan.status === 'CLOSED';
      // A running trade whose stop TIM already moved: the SL is drawn as steps up to where it stands now.
      const steps = plan.stop_steps || [];
      const trailing = !closed && steps.length > 1;
      if (trailing) {
        const points = [...steps];
        if (plan.t2 > steps[steps.length - 1][0]) points.push([plan.t2, steps[steps.length - 1][1]]);
        const series = chart.addLineSeries({
          color: '#ffb020', lineWidth: 2, lineStyle: LWC.LineStyle.Solid, lineType: LWC.LineType.WithSteps,
          lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false,
          title: T.slNow, visible: groups.has(plan.group), autoscaleInfoProvider: () => null,
        });
        series.setData(linePoints(points));
        lines.push({ series, group: plan.group, plan });
      }
      // Box (zones, targets, labels): the positions primitive. A plan without targets keeps the old lines.
      // A boxed running or waiting plan keeps only its blue entry line on top of the box.
      const boxed = positionGeometry(plan) !== null;
      const entryLeg = [plan.entry, '#70a7ff', 2, waiting ? 'dashed' : 'solid', `${plan.label} ${side}`];
      const legs = closed
        ? (boxed ? [] : [[plan.entry, long ? 'rgba(53,211,154,0.7)' : 'rgba(255,101,119,0.7)', 1, 'solid', '']])
        : boxed ? [entryLeg]
        : [entryLeg,
           ...(trailing ? [] : [[plan.stop, '#ff6577', 1, 'dashed', 'SL']]),
           ...plan.targets.map((value, index) => [value, '#35d39a', 1, 'dotted', `TP${index + 1}`])];
      for (const [value, color, width, style, title] of legs) {
        const series = chart.addLineSeries({
          color, lineWidth: width, lineStyle: STYLE[style], lastValueVisible: false, priceLineVisible: false,
          crosshairMarkerVisible: false, title, visible: groups.has(plan.group),
          autoscaleInfoProvider: () => null,
        });
        series.setData(linePoints([[plan.t1, value], [plan.t2, value]]));
        lines.push({ series, group: plan.group, plan });
      }
    }
  }

  function planMarkers(groups) {
    const marks = [];
    for (const plan of (model && model.plans) || []) {
      if (!groups.has(plan.group)) continue;
      const long = plan.direction === 'LONG';
      // Closed trades: the arrow alone, the result sits at the exit dot (no stacked names).
      if (plan.fill_t != null) {
        marks.push({ time: local(plan.fill_t), position: long ? 'belowBar' : 'aboveBar', color: long ? '#35d39a' : '#ff6577',
                     shape: long ? 'arrowUp' : 'arrowDown', size: 0.8, text: plan.status === 'CLOSED' ? '' : `${paperPlanName(plan)} ${long ? 'Long' : 'Short'}` });
      }
      if (plan.close_t != null && plan.net_r != null) {
        const r = Number(plan.net_r);
        marks.push({ time: local(plan.close_t), position: long ? 'aboveBar' : 'belowBar', color: r > 0 ? '#35d39a' : r < 0 ? '#ff6577' : '#8491a3',
                     shape: 'circle', text: `${r >= 0 ? '+' : ''}${EN ? r.toFixed(2) : r.toFixed(2).replace('.', ',')} R` });
      }
    }
    // US-CPI and FOMC release dates (display only): a small square above the candle the release fell in.
    if (groups.has('macro')) {
      for (const ev of (model && model.macro) || []) {
        marks.push({ time: local(ev.time), position: 'aboveBar', color: ev.upcoming ? '#8491a3' : '#f0b429', shape: 'square', size: 0.6,
                     text: macroText(ev) });
      }
    }
    marks.sort((a, b) => a.time - b.time);
    candles.setMarkers(marks);
    drawAhead(groups);
  }

  const macroText = ev => (ev.kind === 'CPI' ? 'CPI' : 'FOMC');
  function drawAhead(groups) {
    const events = groups.has('macro') && model ? model.macro_ahead || [] : [];
    const step = model && model.interval_seconds;
    const last = model && model.candles.length ? model.candles[model.candles.length - 1] : null;
    // Adding or removing the empty candles moves Lightweight Charts' right edge: keep the view where it was,
    // otherwise ticking a layer (or "Untick all") jumps the chart days back.
    const view = chart.timeScale().getVisibleLogicalRange();
    const keepView = () => { if (view) chart.timeScale().setVisibleLogicalRange(view); };
    if (!events.length || !step || !last) { ahead.setMarkers([]); ahead.setData([]); aheadTimes = []; syncSubTimes(); keepView(); return; }
    const at = new Set(events.map(ev => ev.time));
    const points = [];
    for (let t = last.time + step; t <= events[events.length - 1].time; t += step) {
      points.push(at.has(t) ? { time: local(t), value: last.close } : { time: local(t) });
    }
    ahead.setData(points);
    aheadTimes = points.map(point => point.time); syncSubTimes();
    keepView();
    ahead.setMarkers(events.map(ev => ({ time: local(ev.time), position: 'aboveBar', color: '#8491a3', shape: 'square', size: 0.6,
                                         text: macroText(ev) })));
  }
  // Place of the newest candle on the time axis. Lines with points between the candles (daily marks, plan times) take
  // places of their own, so it is not the number of candles: on 1h it was 32 places further right (26.12.2026).
  function lastSlot() {
    const n = model && model.candles.length;
    if (!n) return 0;
    const scale = chart.timeScale(), x = scale.timeToCoordinate(local(model.candles[n - 1].time));
    const slot = x === null ? null : scale.coordinateToLogical(x);
    return slot === null ? n - 1 : slot;
  }
  // Right edge of the default view: the newest candle, or the next release date if it lies close enough
  // (within a third of the view) that the candles stay readable. Farther dates are named in the status line.
  function viewRange(width) {
    const count = lastSlot() + 1;
    let to = count + 8;
    if (shownGroups().has('vp_range')) to = count + EXO.vp.offset + EXO.vp.width + 3;  // room for the profile right of the last candle
    if (shownGroups().has('gex')) to = Math.max(to, count + Math.round(width * 0.25));  // room for the three option columns at the right edge
    if (shownGroups().has('depth')) to = Math.max(to, count + Math.round(width * 0.25));  // room for the order book at the right edge
    if (shownGroups().has('overview') && model.overview) {  // room for the names of the zones, never over the candles
      to = Math.max(to, count + Math.ceil(width * Math.min(0.48, 175 / Math.max(1, box.clientWidth - 80))));
    }
    const ev = shownGroups().has('macro') && (model.macro_ahead || [])[0];
    const step = model.interval_seconds, last = model.candles.length ? model.candles[model.candles.length - 1] : null;
    if (ev && step && last) {
      const edge = count - 1 + Math.round((ev.time - last.time) / step) + 4;
      if (edge > to && edge - to <= width / 3) to = edge;
    }
    return { from: Math.max(0, to - width), to };
  }
  function nextRelease() {
    const ev = model && shownGroups().has('macro') && (model.macro_ahead || [])[0];
    return ev ? `${T.next}: ${macroText(ev)} ${FULL_FMT.format(new Date(Date.parse(ev.at)))}` : '';
  }

  // Bubbles (classic or Exo style), the shaded VWAP bands, the range profile and the VPOC lines.
  function setExoLayers(groups) {
    bubbles.visible = groups.has('bubbles') || groups.has('bubbles_exo');
    bubbles.exo = groups.has('bubbles_exo') && !groups.has('bubbles');
    vwapFill.visible = groups.has('vwap_bands');
    zoneFill.visible = groups.has('gamma_ob');
    overview.visible = groups.has('overview');
    elliott.visible = groups.has('elliott');
    monkey.visible = groups.has('monkey');
    gexBars.visible = groups.has('gex');
    const rangeOn = groups.has('vp_range');
    const openRange = rangeOn && !vpr.visible && model && model.candles.length;  // newly switched on: make room right of the candles
    vpr.visible = rangeOn;
    if (openRange) chart.timeScale().setVisibleLogicalRange(viewRange(168));
    vpoc.visible = groups.has('vpoc');
    tape.visible = groups.has('tape');
    const depthOn = groups.has('depth');
    const openDepth = depthOn && !depth.visible && model && model.candles.length;  // newly switched on: room for the book right of the candles
    depth.visible = depthOn;
    if (openDepth) chart.timeScale().setVisibleLogicalRange(viewRange(168));
    if (depthOn) depth.poll(); else depth.stop();
    for (const layer of [bubbles, vwapFill, zoneFill, overview, elliott, monkey, gexBars, vpr, vpoc, tape, depth]) if (layer.requestUpdate) layer.requestUpdate();
  }
  function applyVisibility(groups) {
    planMarkers(groups);
    for (const item of lines) item.series.applyOptions({ visible: groups.has(item.group) });
    for (const series of flipTrail) series.applyOptions({ visible: groups.has('gamma') });
    labelLines(groups);
    tpo.visible = groups.has('tpo');
    vp.visible = groups.has('vp');
    fp.visible = groups.has('fp');
    liq.visible = groups.has('liq');
    liqev.visible = groups.has('liqev');
    fib.visible = groups.has('fib');
    setExoLayers(groups);
    layoutBands(groups);
    positions.groups = groups;
    if (positions.requestUpdate) positions.requestUpdate();
    reading.groups = groups;
    if (reading.requestUpdate) reading.requestUpdate();
    if (tpo.requestUpdate) tpo.requestUpdate();
    showOverview();
  }

  // A chart line may only use times of candles: every other time gets a place of its own on the time axis, which
  // pushes the candles apart while the windows below stay put (28.12.2026: 46 such places on BTC 15m, all from the
  // flip trail). Each time moves to the candle it falls into; later than the newest candle stays as it is.
  function onCandle(time) {
    const bars = model.candles;
    if (!bars.length || time >= bars[bars.length - 1].time + (model.interval_seconds || 0)) return time;
    let low = 0, high = bars.length - 1;
    while (low < high) { const mid = (low + high + 1) >> 1; if (bars[mid].time <= time) low = mid; else high = mid - 1; }
    return bars[low].time;
  }
  function linePoints(pairs) {  // [time, price] in rising order; two in one candle: the later one counts
    const points = new Map();
    for (const [time, value] of pairs) points.set(local(onCandle(time)), value);
    return [...points].map(([time, value]) => ({ time, value }));
  }

  function drawLines() {
    for (const item of lines) chart.removeSeries(item.series);
    for (const series of flipTrail) chart.removeSeries(series);
    lines = [];
    flipTrail = [];
    const groups = shownGroups();
    for (const d of model.drawings) {
      if (d.past && d.key === 'flip') continue;  // drawn as one pale line, see drawFlipTrail
      const series = chart.addLineSeries({
        color: d.color, lineWidth: ['trend', 'week', 'month', 'quarter', 'year', 'vwap'].includes(d.group) ? 2 : 1,
        // Finished segments (BOS/MSS, broken trend lines) get no label on the price axis: they are history, not a live level.
        lineStyle: STYLE[d.style] ?? LWC.LineStyle.Solid, lastValueVisible: false, priceLineVisible: false,
        crosshairMarkerVisible: false, title: '', visible: groups.has(d.group),
        autoscaleInfoProvider: () => null,  // levels never squeeze the candles
      });
      // A running line (VWAP) brings its own points; levels and segments have two.
      const points = d.curve ? [...d.curve] : [[d.t1, d.p1], [d.t2, d.p2]];
      const mid = d.tm != null && d.tm > d.t1 && d.tm < d.t2;
      if (mid) points.splice(1, 0, [d.tm, d.p1]);  // BOS/MSS: horizontal, label in the middle
      // Uzi 21.11.2026 "schreib die einfach auf den Chart": a name centred on the line start stood half outside the
      // chart when the line began at the left edge. Flat levels carry their name a few candles into the line instead.
      d.tl = null;
      const step = model.interval_seconds || 0;
      if (!mid && !d.curve && step && d.p1 === d.p2 && d.t2 - d.t1 >= 2 * NAME_SHIFT * step) {
        d.tl = d.t1 + NAME_SHIFT * step;
        points.splice(1, 0, [d.tl, d.p1]);
      }
      series.setData(linePoints(points));
      lines.push({ series, group: d.group, drawing: d });
    }
    drawFlipTrail(groups);
    labelLines(groups);
    positions.groups = groups;
    reading.groups = groups;
    if (reading.requestUpdate) reading.requestUpdate();
    drawPlans(groups);
    planMarkers(groups);
  }

  // Uzi 24.12.2026: the short earlier gamma-flip stretches carry no name and were mistaken for unfinished auctions,
  // and the chart looked too full. They are not drawn one by one any more: they join into one pale line (a step from one stretch to the next); a recording gap breaks the line, it is not
  // bridged. One name, "Gamma Flip (past)", sits under the middle of the newest line, away from the current flip's name.
  function drawFlipTrail(groups) {
    const step = model.interval_seconds || 0;
    const past = model.drawings.filter(d => d.past && d.key === 'flip' && d.t2 > d.t1).sort((a, b) => a.t1 - b.t1);
    const chains = [];
    for (const d of past) {
      const chain = chains[chains.length - 1];
      const prev = chain && chain[chain.length - 1];
      if (prev && d.t1 - prev.t2 <= Math.max(step, 60)) chain.push(d); else chains.push([d]);
    }
    chains.forEach((chain, index) => {
      const series = chart.addLineSeries({
        color: 'rgba(255,176,32,0.45)', lineWidth: 1, lineStyle: LWC.LineStyle.Solid, lineType: LWC.LineType.WithSteps, lastValueVisible: false,
        priceLineVisible: false, crosshairMarkerVisible: false, title: '', visible: groups.has('gamma'),
        autoscaleInfoProvider: () => null,
      });
      series.setData(linePoints(chain.flatMap(d => [[d.t1, d.p1], [d.t2, d.p2]])));
      if (index === chains.length - 1) {
        const mid = chain[Math.floor(chain.length / 2)];
        series.setMarkers([{ time: local(mid.t1), position: 'belowBar',
          color: 'rgba(255,176,32,0.6)', shape: 'circle', size: 0.3, text: EN ? 'Gamma Flip (past)' : 'Gamma Flip (früher)' }]);
      }
      flipTrail.push(series);
    });
  }

  // Names of the level lines, with shown lines that sit on the same spot merged into one text
  // (Uzi 11.11.2026: "1h Trend lows" and "1h BOS target" started at the same swing low and their
  // names lay on top of each other; "1D Low" and "1h BOS target" had two boxes with the same price).
  // Names at the line start: closer than 0.05 % counts as the same spot (the texts would cover each other).
  const near = (a, b) => Math.abs(a - b) <= Math.abs(b) * 0.0005;
  const PAST_NAME_BARS = 24;
  const LINE_NAMES = 24;  // line names on the chart at most, the ones nearest to the price
  const LINE_NAME_GAP = 16;  // pixels between two names, about one text line  // candles an earlier gamma level must have stood to keep its name on the chart
  // The names depend on the zoom (pixel gap, visible range): pick them again shortly after a pan or zoom.
  let relabelTimer = null;
  chart.timeScale().subscribeVisibleLogicalRangeChange(() => {
    clearTimeout(relabelTimer);
    relabelTimer = setTimeout(() => { if (model && lines.length) labelLines(shownGroups()); }, 300);
  });
  function labelLines(groups) {
    const shown = lines.filter(item => item.drawing && groups.has(item.group));
    for (const item of lines) {
      if (item.drawing && !groups.has(item.group)) item.series.setMarkers([]);
    }
    // Name at the start of the segment (BOS/MSS: in the middle, above a break up, below a break down);
    // short segments (a level from the last few candles) keep only the label on the price axis,
    // otherwise the texts pile up at the right edge.
    const markers = [];
    // Uzi 11.12.2026 (1h, "Show all", every layer on): dozens of names covered the candles. Only the names of the
    // LINE_NAMES lines nearest to the price stay; the other lines keep their dot and their line, without text.
    // Names also keep LINE_NAME_GAP pixels between each other at the current zoom (the chart reloads every few
    // seconds, so they follow a zoom); a line outside the visible price range gets no name.
    const named = new Set(), rows = [];
    for (const item of shown.filter(it => !(it.drawing.past && (it.drawing.bars || 0) < PAST_NAME_BARS))
      .sort((a, b) => Math.abs(a.drawing.p2 - model.last) - Math.abs(b.drawing.p2 - model.last))) {
      if (named.size >= LINE_NAMES) break;
      const y = candles.priceToCoordinate(item.drawing.p2);
      if (y === null || y < 0) continue;
      if (rows.some(r => Math.abs(r - y) < LINE_NAME_GAP)) continue;
      rows.push(y);
      named.add(item);
    }
    for (const item of shown) {
      const d = item.drawing;
      // Earlier gamma levels and zones (Uzi 11.12.2026): only a stretch that stood a while carries its name, else
      // the walls that flip between two strikes cover the chart with dots; the line itself always stays.
      if (d.past && (d.bars || 0) < PAST_NAME_BARS) { item.series.setMarkers([]); continue; }
      const mid = d.tm != null && d.tm > d.t1 && d.tm < d.t2;
      const structure = d.group === 'structure';
      const position = structure ? (d.direction === 'UP' ? 'aboveBar' : 'belowBar') : (d.p2 >= model.last ? 'aboveBar' : 'belowBar');
      // Uzi 21.11.2026: the names stand on the chart only; the price axis keeps the number without a name.
      // Runde 4: a narrow chart shows the short label (d.label) instead of the long name with market and timeframe.
      const name = narrow() ? d.label : d.mark || d.label;
      const text = named.has(item) ? name + (d.clipped ? ' ←' : '') : '';
      const marker = {
        time: local(onCandle(mid ? d.tm : d.tl || d.t1)), position,
        color: d.color, shape: structure ? (d.direction === 'UP' ? 'arrowUp' : 'arrowDown') : 'circle', size: structure ? 0.6 : 0.4,
        text,
      };
      // Uzi 21.11.2026 "Namen": on a phone "1D VAH" and "1D High" (0,02 % apart, one candle apart) lay on top of each other.
      // Names within 0,3 % of an earlier one (same side) share its text, wherever on the time axis they start:
      // their texts sit at about the same height and cover each other once the names move into the lines.
      const twin = text && markers.find(m => m.text && m.marker.position === position && Math.abs(d.p1 - m.price) <= Math.abs(m.price) * 0.003);
      if (twin) {
        // At most two names in one text (a phone has no room for more): the rest as "+N".
        twin.names.push(text);
        twin.marker.text = twin.names.slice(0, 2).join(' · ') + (twin.names.length > 2 ? ` +${twin.names.length - 2}` : '');
        twin.series.setMarkers([twin.marker]);
        marker.text = '';
      }
      item.series.setMarkers([marker]);
      markers.push({ marker, series: item.series, price: d.p1, text: marker.text, names: marker.text ? [marker.text] : [] });
    }
    if (narrow()) hideCoveredNames(markers);
    // Uzi 21.11.2026: no level boxes on the price axis at all (no name, no number); the names stand on the chart.
    for (const item of shown) item.series.applyOptions({ lastValueVisible: false, title: '' });
  }

  // Runde 4 (27.12.2026): short texts alone do not keep two names on one height apart. Rects in (the name nearest
  // to the price first), the ones that stay out: a text that covers one set before it, or reaches past the left or
  // right edge of the drawing area (without the price axis), gets no room. Pure, so a test runs it with node.
  function visibleTexts(rects, left, right, gap = 4) {
    const stay = [];
    for (const r of rects) {
      if (r.x < left || r.x + r.w > right) continue;
      if (stay.some(b => r.x - gap < b.x + b.w && r.x + r.w + gap > b.x && r.y - gap < b.y + b.h && r.y + r.h + gap > b.y)) continue;
      stay.push(r);
    }
    return stay;
  }
  // Korrektur zu Runde 4 (PRUEFUNG3): the library takes shape size and gap from the current candle gap, so fixed
  // values were wrong once zoomed in. Its four steps, copied literally from the vendor file: xt makes an odd
  // number, oi clamps the gap to 12..30 px first, ui an even one, ci is the gap (at least 3 px).
  const libXt = t => { const i = Math.ceil(t); return i % 2 == 0 ? i - 1 : i; };
  const libOi = (t, i) => libXt(Math.min(Math.max(t, 12), 30) * i);
  const libUi = t => { const i = Math.ceil(libOi(t, 1)); return i % 2 != 0 ? i - 1 : i; };
  const libCi = t => Math.max(libOi(t, .1), 3);
  // The middle of a marker's text, in pixels from its price: aboveBar -(d + r + 0.6 * 12), belowBar d + 2 * r +
  // 0.6 * 12, with d = ui(barSpacing) * size and r = ci(barSpacing), font 12 px. Pure, so a test holds it against
  // the library's own functions with node.
  function nameOffset(barSpacing, size, above) {
    const d = libUi(barSpacing) * (typeof size === 'number' && isFinite(size) ? Math.max(size, 0) : 1), r = libCi(barSpacing);
    return above ? -(d + r + 0.6 * 12) : d + 2 * r + 0.6 * 12;
  }
  // Where the library (lightweight-charts 4.2.3) puts a marker's text, read in its code, see BAU.md: centred on the
  // bar's x; the row of the marker's own series at exactly this time gives the price (a level: one value, so
  // high = low). Shape size and gap come from the current candle gap, see nameOffset, not from fixed values.
  let nameCtx = null;
  function hideCoveredNames(markers) {
    const scale = chart.timeScale(), right = scale.width(), barSpacing = scale.options().barSpacing;
    if (!nameCtx) nameCtx = document.createElement('canvas').getContext('2d');
    nameCtx.font = NAME_FONT;
    const rects = [];
    for (const m of markers.filter(m => m.text).sort((a, b) => Math.abs(a.price - model.last) - Math.abs(b.price - model.last))) {
      const x = scale.timeToCoordinate(m.marker.time), y = m.series.priceToCoordinate(m.price);
      if (x === null || y === null) continue;       // not to tell: the text stays as before
      const w = nameCtx.measureText(m.marker.text).width;
      const mitte = y + nameOffset(barSpacing, m.marker.size, m.marker.position === 'aboveBar');
      rects.push({ x: x - w / 2, y: mitte - 6, w, h: 12, m });
    }
    const stay = new Set(visibleTexts(rects, 0, right));
    for (const r of rects) if (!stay.has(r)) { r.m.marker.text = ''; r.m.series.setMarkers([r.m.marker]); }
  }


  function setLegend(bar) {
    if (!model) return;
    const head = `${model.symbol} · ${model.timeframe}`;
    if (!bar) { legend.textContent = `${head} · ${T.price} ${fmt(model.last)}${emaText()}`; return; }
    const change = bar.open ? ((bar.close - bar.open) / bar.open * 100) : 0;
    legend.textContent = `${head} · O ${fmt(bar.open)} H ${fmt(bar.high)} L ${fmt(bar.low)} C ${fmt(bar.close)} (${change >= 0 ? '+' : ''}${(EN ? change.toFixed(2) : change.toFixed(2).replace('.', ','))} %)${emaPoints.length && emaAtBar == null ? '' : emaText(emaAtBar)}`;
  }

  // Calm or restless BTC day (day_light.py, Uzi 24.12.2026 "ampel"): how far, never which way; hidden when unknown or over.
  function showDayLight() {
    if (!dayBox) return;
    const d = model && model.day_light;
    dayBox.hidden = !d || Date.now() >= Date.parse(d.until);
    if (dayBox.hidden) return;
    const restless = d.state === 'restless';
    const pct = v => v.toFixed(1).replace('.', EN ? '.' : ',');
    const usd = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 }).format(d.move_usd);
    const until = new Date(d.until);
    const end = `${DAY_FMT.format(until)} ${TIME_FMT.format(until)}`;
    dayBox.className = 'tc-day tc-day--' + (restless ? 'restless' : 'calm');
    const name = document.createElement('b');
    name.textContent = EN ? `Today: rather ${restless ? 'restless' : 'calm'}` : `Heute eher ${restless ? 'unruhig' : 'ruhig'}`;
    const text = document.createElement('span');
    text.textContent = EN
      ? `On such days (2021–2022) BTC was on average ${pct(d.move_pct)} % (≈ ${usd} $) away by the next morning, higher or lower · until ${end}`
      : `An solchen Tagen (2021–2022) lag Bitcoin am nächsten Morgen im Schnitt ${pct(d.move_pct)} % (≈ ${usd} $) entfernt, höher oder tiefer · gilt bis ${end}`;
    dayBox.replaceChildren(name, text);
  }

  // TIM overview above the chart: the sum in one line, one button per layer (opens its own layout), the way up and down.
  const OVER_LAYERS = [['auction', EN ? 'Auction' : 'Auktion', 'tim:auction'], ['tpo', 'TPO', 'tim:tpo'], ['vp', 'Volume Profile', 'tim:vp'],
    ['vwap', 'VWAP', 'tim:vwap'], ['flow', 'Orderflow', 'tim:orderflow'], ['structure', EN ? 'Structure' : 'Struktur', 'tim:structure']];
  function showOverview() {
    if (!overBox) return;
    overBox.hidden = !model || !shownGroups().has('overview');
    if (overBox.hidden) return;
    const o = model.overview;
    const make = (tag, cls, text) => { const node = document.createElement(tag); node.className = cls; node.textContent = text; return node; };
    if (!o) {
      overBox.replaceChildren(make('span', 'tc-over__note', EN ? 'Too little data for the overview here: choose another coin or timeframe.' : 'Hier fehlen Daten für das Gesamtbild: bitte andere Münze oder anderen Zeitrahmen wählen.'));
      return;
    }
    const lean = EN ? { 1: 'rather up', '-1': 'rather down', 0: 'no clear picture' } : { 1: 'eher aufwärts', '-1': 'eher abwärts', 0: 'kein klares Bild' };
    const count = EN ? `${o.up} up, ${o.down} down, ${o.neutral} neutral` : `${o.up} hoch, ${o.down} runter, ${o.neutral} neutral`;
    const view = EN ? { day: 'Today', week: 'This week', month: 'Month and quarter' } : { day: 'Heute', week: 'Diese Woche', month: 'Monat und Quartal' };
    const head = make('b', 'tc-over__sum', o.up + o.down + o.neutral ? `${view[o.view]}: ${lean[o.lean]} (${count})` : `${view[o.view]}: ${EN ? 'no values yet' : 'noch keine Werte'}`);
    const row = make('div', 'tc-over__row', '');
    for (const [key, name, target] of OVER_LAYERS) {
      if (!(key in o.votes)) continue;  // this layer says nothing at this distance
      const v = o.votes[key];
      const say = v === null || v === undefined ? (EN ? 'no data' : 'keine Daten') : v > 0 ? (EN ? 'up' : 'hoch') : v < 0 ? (EN ? 'down' : 'runter') : 'neutral';
      const node = make('button', 'tc-over__layer tc-over__layer--' + (v > 0 ? 'up' : v < 0 ? 'down' : 'flat'), `${name} ${v > 0 ? '▲' : v < 0 ? '▼' : '–'}`);
      node.type = 'button';
      node.setAttribute('aria-label', `${name}: ${say}. ${EN ? 'Open the details' : 'Einzelheiten öffnen'}`);
      node.title = EN ? 'Open the details' : 'Einzelheiten öffnen';
      node.addEventListener('click', () => applyLayout(target));
      row.append(node);
    }
    const way = up => {
      const side = o.zones.filter(z => (up ? z.high > model.last : z.low < model.last));
      if (!up) side.reverse();
      if (!side.length) return EN ? `${up ? 'Above' : 'Below'}: no mark left` : `${up ? 'Oben' : 'Unten'}: keine Marke mehr`;
      const edge = fmt(up ? side[0].high : side[0].low), room = side[1] && fmt(up ? side[1].low : side[1].high);
      return `${EN ? (up ? 'Above' : 'Below') : (up ? 'Über' : 'Unter')} ${edge}: ${room ? (EN ? `next mark ${room}` : `nächste Marke ${room}`) : (EN ? 'no further mark' : 'dahinter keine Marke')}`;
    };
    const note = (o.day_young ? (EN ? 'There are no values for today yet. ' : 'Für heute gibt es noch keine Werte. ') : '')
      + (EN ? 'Describes the situation, not a signal.' : 'Beschreibt nur die Lage, kein Signal.');
    const focused = [...overBox.querySelectorAll('button')].indexOf(document.activeElement);  // the 5 s refresh keeps the keyboard focus
    overBox.replaceChildren(head, row, make('span', 'tc-over__way', way(true)), make('span', 'tc-over__way', way(false)), make('span', 'tc-over__note', note));
    if (focused >= 0) overBox.querySelectorAll('button')[focused].focus();
  }

  let hovering = false;  // the legend shows the bar under the mouse: the live price must not overwrite it
  chart.subscribeCrosshairMove(param => {
    const bar = param && param.time ? param.seriesData.get(candles) : null;
    hovering = !!bar;
    const ema = bar && param.seriesData.get(emaSeries);
    emaAtBar = ema ? ema.value : null;
    setLegend(bar || null);
  });

  // Candles every 5 s (Uzi 10.12.2026: "schneller die live data"); the server keeps klines up to 10 s (chart_live.KlineCache).
  const LIVE_EVERY_MS = 5000;
  // Live price (Uzi 10.12.2026, "kurs live": TIM was up to 15 s behind MMT). The newest candle moves every second
  // from /api/chart/tick (chart_live.latest_candle: the last two klines, kept one second on the server); the full
  // model with all layers still comes every LIVE_EVERY_MS. Index and USDT.D answer empty and keep the 5 s refresh.
  const TICK_EVERY_MS = 1000;
  let tickTimer = null, tickBusy = false;
  async function tick() {
    clearTimeout(tickTimer);
    if (!running || document.hidden) return;
    if (model && model.candles && model.candles.length && !tickBusy) {
      tickBusy = true;
      const want = { symbol: model.symbol, tf: model.timeframe, market: model.candle_market || 'spot' };
      try {
        const response = await fetch(`/api/chart/tick?symbol=${encodeURIComponent(want.symbol)}&tf=${encodeURIComponent(want.tf)}&market=${encodeURIComponent(want.market)}`, { cache: 'no-store' });
        const t = response.ok ? await response.json() : null;
        const last = model && model.candles.length ? model.candles[model.candles.length - 1] : null;
        if (t && t.time && last && model.symbol === want.symbol && model.timeframe === want.tf &&
            (model.candle_market || 'spot') === want.market && t.time >= last.time) {
          const bar = { time: t.time, open: t.open, high: t.high, low: t.low, close: t.close, volume: t.volume, closed: !!t.closed };
          if (t.time === last.time) Object.assign(last, bar); else model.candles.push(bar);
          candles.update({ time: local(t.time), open: t.open, high: t.high, low: t.low, close: t.close });
          volume.update({ time: local(t.time), value: t.volume, color: t.close >= t.open ? 'rgba(38,166,154,0.35)' : 'rgba(239,83,80,0.35)' });
          model.last = t.close;
          emaPoints = emaLine(model.candles, EMA_LENGTH);
          if (emaPoints.length) emaSeries.update({ time: local(t.time), value: emaPoints[emaPoints.length - 1].value });
          if (!hovering) setLegend(null);
        }
      } catch (error) { /* offline or a switch in between: the next second or the full refresh tries again */ }
      tickBusy = false;
    }
    if (running && !document.hidden) tickTimer = setTimeout(tick, TICK_EVERY_MS);
  }

  async function load() {
    clearTimeout(timer);
    if (!running) return;
    // Only on the first load or a switch of coin/timeframe: the 5 s refresh must not flicker the status line.
    if (first || !model || model.symbol !== symbol || model.timeframe !== timeframe) status.textContent = T.loading;
    try {
      const ticket = ++request;  // only the newest request may draw (a slow 1h answer must not overwrite 4h)
      const response = await fetch(`/api/chart/live?symbol=${encodeURIComponent(symbol)}&tf=${encodeURIComponent(timeframe)}&market=${encodeURIComponent(market)}`, { cache: 'no-store' });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const next = await response.json();
      if (ticket !== request) return;
      if (reloadOnNewVersion(next.app_version)) return;
      const keep = first ? null : chart.timeScale().getVisibleLogicalRange();
      const slotBefore = lastSlot();
      const sameView = model && model.symbol === next.symbol && model.timeframe === next.timeframe;
      model = next;
      fp.byTime = new Map(model.candles.map(c => [c.time, c]));
      buildLayers();
      candles.setData(model.candles.map(c => ({ time: local(c.time), open: c.open, high: c.high, low: c.low, close: c.close })));
      volume.setData(model.candles.map(c => ({ time: local(c.time), value: c.volume, color: c.close >= c.open ? 'rgba(38,166,154,0.35)' : 'rgba(239,83,80,0.35)' })));
      drawEma();
      syncSubTimes();
      drawLines();
      drawBands();
      showMarket();
      { const groups = shownGroups(); layoutBands(groups); tpo.visible = groups.has('tpo'); vp.visible = groups.has('vp'); fp.visible = groups.has('fp'); liq.visible = groups.has('liq'); liqev.visible = groups.has('liqev'); fib.visible = groups.has('fib'); setExoLayers(groups); }
      if (first || !sameView) {
        // The AI overlay explains the last 24 candles: start on those, with room for the boxes.
        const start = findLayout(activeLayout());
        chart.timeScale().setVisibleLogicalRange(viewRange(activeLayout() === 'tim:ai' ? 34 : (start && start.view) || 168));
        first = false;
      } else if (keep) {
        // With the newest candle in view the chart moves on with it; a look at the past stays where it is.
        const by = keep.to >= slotBefore ? lastSlot() - slotBefore : 0;
        chart.timeScale().setVisibleLogicalRange({ from: keep.from + by, to: keep.to + by });
      }
      setLegend(null);
      showDayLight();
      showOverview();
      const notes = (model.notes || []).concat(model.footprint && model.footprint.note ? [model.footprint.note] : []).join(' · ');
      const trades = model.trades_updated_at ? ` · Trades: ${model.trade_source} (${T.asOf} ${new Date(model.trades_updated_at).toLocaleTimeString(LOCALE)})` : '';
      const h = model.perp_health;
      const health = h && h.checks ? ' · ' + P.health(h.checks_ok, h.checks, h.gaps) : '';
      const bandNotes = [model.cvd && model.cvd.note].filter(Boolean);
      const allNotes = [nextRelease(), notes, ...bandNotes].filter(Boolean).join(' · ');
      let fresh = '';
      status.classList.remove('tc-live-status--stale');
      if (model.last_closed) {
        const closed = new Date(model.last_closed);
        const age = Math.max(0, Math.round((Date.now() - closed.getTime()) / 60000));
        const stale = model.stale_after_seconds && age * 60 > model.stale_after_seconds;
        fresh = T.lastCandle(closed.toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit' }), age) + (stale ? ' · ' + T.stale : '') + ' · ';
        if (stale) status.classList.add('tc-live-status--stale');
      }
      status.textContent = fresh + `${model.candles.length} ${T.candles} · Level: ${model.level_source || '–'}${trades}${health} · ${new Date().toLocaleTimeString(LOCALE)}` + (allNotes ? ' · ' + allNotes : '');
    } catch (error) {
      status.textContent = T.failed(error.message);
      showDayLight();  // an outage must not leave yesterday's light standing
    } finally {
      if (running) timer = setTimeout(load, LIVE_EVERY_MS);
    }
  }

  root.addEventListener('click', event => {
    const tab = event.target.closest && event.target.closest('a[data-tf]');
    if (tab) {
      event.preventDefault();
      // Inside the timeframe views (1 hour, 4 hours, day) the tab brings the view of that timeframe, not only its candles.
      const here = findLayout(activeLayout()), there = TIM_LAYOUTS.find(item => item.part === 'byTime' && item.tf === tab.dataset.tf);
      if (here && here.part === 'byTime' && there && there !== here && model) { applyLayout(there.id); return; }
      if (here && here.part === 'byTime' && !there && model) applyLayout('tim:overview');  // no view for this timeframe: its name must not stay
      timeframe = tab.dataset.tf;
      markTabs();
      if (PANE) rememberPane();
      else {
        host.dataset.tf = timeframe;
        const url = new URL(location.href);
        url.searchParams.set('tf', timeframe);
        history.replaceState(null, '', url);
      }
      load();
      return;
    }
    const coin = PANE && event.target.closest && event.target.closest('a[data-symbol]');
    if (coin) {  // second pane: the coin changes in place, the page (and the first chart) stays
      event.preventDefault();
      if (coin.dataset.symbol !== symbol) { symbol = coin.dataset.symbol; markTabs(); rememberPane(); buildLayouts(); load(); }
      return;
    }
    const action = event.target.closest && event.target.closest('[data-action]');
    if (!action) return;
    if (action.dataset.action === 'split') { setSplit(PANE ? false : !secondPane || !secondPane.shown()); return; }
    if (action.dataset.action === 'market' && action.dataset.market && action.dataset.market !== market) {
      market = action.dataset.market;
      try { localStorage.setItem(MARKET_STORE, market); } catch (error) { /* ignore */ }
      showMarket();
      load();
      return;
    }
    if (action.dataset.action === 'now' && model) {  // the newest candle at the right edge (or a release date close behind it)
      autoPrice();  // and the price axis back to the candles in view
      const range = chart.timeScale().getVisibleLogicalRange();
      chart.timeScale().setVisibleLogicalRange(viewRange(range ? range.to - range.from : 168));
    }
    if (action.dataset.action === 'fit') { autoPrice(); chart.timeScale().fitContent(); }
    if (action.dataset.action === 'plans') {
      // Only TIM's current paper trades (Lagebild, KI-Gehirn) on the candles: levels and the old rule plans off (Uzi 15.12.2026).
      const groups = new Set(Object.keys(model ? model.groups : {}).filter(key => NEW_PLANS.includes(key)));
      layers.querySelectorAll('input').forEach(node => { node.checked = groups.has(node.value); });
      saveGroups(groups); applyVisibility(groups); layoutChanged();
    }
    if (action.dataset.action === 'none') {
      // Every tick off: only the candles stay.
      const groups = new Set();
      layers.querySelectorAll('input').forEach(node => { node.checked = false; });
      saveGroups(groups); applyVisibility(groups); layoutChanged();
    }
    if (action.dataset.action === 'footprint' && model) {  // the last candles, about 70 px each: room for bid × ask numbers
      const count = lastSlot() + 1;
      const shown = Math.max(3, Math.floor((box.clientWidth - 80) / 70));  // 80 px: price axis
      chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, count - shown), to: count + 1 });
      if (!fp.visible) {
        const groups = shownGroups(); groups.add('fp'); saveGroups(groups); applyVisibility(groups); layoutChanged();
        const input = layers.querySelector("input[value='fp']"); if (input) input.checked = true;
      }
    }
    if (action.dataset.action === 'reset') {  // back to TIM Standard, saved: an empty store would mean the Lesen start view
      const groups = new Set(model ? model.default_groups : []);
      saveGroups(groups);
      layers.querySelectorAll('input').forEach(node => { node.checked = groups.has(node.value); });
      applyVisibility(groups); setActiveLayout('tim:standard'); buildLayouts(); }
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { load(); tick(); } else { clearTimeout(timer); clearTimeout(tickTimer); }
  });
  matchTimeframe();
  load();
  tick();
  return {
    lines: drawPageLines,
    shown: () => running,
    pause() { running = false; request += 1; clearTimeout(timer); clearTimeout(tickTimer); depth.stop(); },
    resume() { running = true; load(); tick(); },
  };
  }
  const firstPane = start('');
  // The text around the chart (every element with data-fresh) and the lines of /desk are written by the server: fetch it again every two minutes, and say so when that fails, so
  // an old text never looks new (Uzi 26.12.2026).
  const TEXT_EVERY_MS = 120000, TEXT_OLD_MS = 300000, TEXT_LIMIT_MS = 30000;
  function keepTextFresh() {
    const boxes = [...document.querySelectorAll('[data-fresh]')], textAge = document.getElementById('tc-text-age');
    if (!boxes.length || !textAge) return;
    let textAt = Date.now(), textBusy = false;
    const de = host.dataset.lang !== 'en';
    const showAge = () => {
      const old = Date.now() - textAt > TEXT_OLD_MS;
      const at = new Date(textAt).toLocaleString(de ? 'de-DE' : 'en-GB', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
      textAge.hidden = false;
      textAge.className = old ? 'sev sev--warn' : 'cc-note';
      textAge.textContent = old ? (de ? `Achtung: Text veraltet, zuletzt geladen ${at}.` : `Note: this text is out of date, last loaded ${at}.`)
        : (de ? `Text geladen ${at}, alle zwei Minuten neu.` : `Text loaded ${at}, refreshed every two minutes.`);
    };
    const refreshText = async () => {
      if (document.hidden || textBusy) return;
      textBusy = true;
      const stop = new AbortController(), limit = setTimeout(() => stop.abort(), TEXT_LIMIT_MS);
      try {
        const response = await fetch(location.pathname + location.search, { cache: 'no-store', signal: stop.signal });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const page = new DOMParser().parseFromString(await response.text(), 'text/html');
        const fresh = boxes.map(box => page.getElementById(box.id));
        if (fresh.some(node => !node || !node.textContent.trim())) throw new Error('no text');
        boxes.forEach((box, n) => {
          const open = [...box.querySelectorAll('details')].map(node => node.open);
          fresh[n].querySelectorAll('details').forEach((node, i) => { node.open = !!open[i]; });
          box.replaceChildren(...fresh[n].childNodes);
        });
        const live = page.getElementById('tc-live');
        if (host.dataset.lines && live && live.dataset.lines && firstPane) firstPane.lines(pageLines(live.dataset.lines));
        textAt = Date.now();
      } catch (error) { /* the age line says it */ } finally { clearTimeout(limit); textBusy = false; showAge(); }
    };
    showAge();
    setInterval(refreshText, TEXT_EVERY_MS);
    setInterval(showAge, 30000); // on its own clock: the warning must come even if a request hangs
    document.addEventListener('visibilitychange', () => { if (!document.hidden && Date.now() - textAt > TEXT_EVERY_MS) refreshText(); });
  }
  // The text stands after this script in the page, so wait until the page is read.
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', keepTextFresh); else keepTextFresh();
  let split = false;
  try { split = localStorage.getItem(SPLIT_STORE) === '1'; } catch (error) { /* ignore */ }
  if (split) setSplit(true);
})();
