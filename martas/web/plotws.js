// plotws.js - MARCOS WebSocket Live Plotter (Darkmode & Interactive Controls)

(function () {
    const serveraddr = location.host ? location.host.split(':')[0] : 'localhost';
    const urlParams = new URLSearchParams(window.location.search);
    const wsPort = urlParams.get('port') || 5000;
    const wsUrl = `ws://${serveraddr}:${wsPort}/`;
    const sensorblacklist = ['', 'none'];

    let wsconnection = null;
    let reconnectTimer = null;
    let manualClose = false;
    let isPaused = false;
    let chartHeight = 180;
    let timeWindowSeconds = 180;

    // Speichert alle Signale: signals["SENSORID#0"] = { head, chart, timeSeries, card, canvas, checkbox, valueEl, scaleEl, hasStaticScale, visible }
    const signals = {};
    const sensorGroups = {};

    // DOM-Elemente
    const maindiv = document.getElementById('maindiv');
    const sensorListEl = document.getElementById('sensor-list');
    const debugEl = document.getElementById('debug');
    const wsStatusBadge = document.getElementById('ws-status');
    const wsStatusText = document.getElementById('ws-status-text');
    const serverInfoEl = document.getElementById('server-info');

    const timeWindowSelect = document.getElementById('timeWindowSelect');
    const heightSlider = document.getElementById('heightSlider');
    const heightValueEl = document.getElementById('heightValue');
    const layoutSelect = document.getElementById('layoutSelect');
    const yPaddingSelect = document.getElementById('yPaddingSelect');
    const pauseBtn = document.getElementById('pauseBtn');
    const selectAllBtn = document.getElementById('selectAllBtn');
    const selectNoneBtn = document.getElementById('selectNoneBtn');
    const interpolationSelect = document.getElementById('interpolationSelect');

    let currentYPadding = Number(yPaddingSelect.value) || 0;

    serverInfoEl.textContent = `WebSocket: ${wsUrl}`;

    function hasStaticScale(settings) {
        return (
            settings &&
            typeof settings.minValue === 'number' &&
            Number.isFinite(settings.minValue) &&
            typeof settings.maxValue === 'number' &&
            Number.isFinite(settings.maxValue)
        );
    }

    function formatScaleLabel(sig) {
        if (sig.hasStaticScale) {
            return `[${sig.chart.options.minValue} .. ${sig.chart.options.maxValue}]`;
        }
        const padLabel = currentYPadding > 0 ? `±${currentYPadding}` : '5%';
        return `[Auto ${padLabel}]`;
    }

    function updateScaleLabels() {
        Object.values(signals).forEach(sig => {
            if (sig.scaleEl) {
                sig.scaleEl.textContent = formatScaleLabel(sig);
            }
        });
    }

    /**
     * Berechnet min/max ausschließlich aus den Punkten im aktuell sichtbaren Zeitfenster
     */
    function computeVisibleRange(timeSeries, fallbackRange) {
        const data = timeSeries && Array.isArray(timeSeries.data) ? timeSeries.data : null;
        if (!data || data.length === 0) {
            return fallbackRange;
        }

        const delay = (typeof streamtosettings !== 'undefined' && typeof streamtosettings.Delay === 'number')
            ? streamtosettings.Delay
            : 0;
        const now = Date.now() - delay;
        const cutoff = now - timeWindowSeconds * 1000;

        let min = Infinity;
        let max = -Infinity;

        for (let i = 0; i < data.length; i++) {
            const point = data[i];
            if (!Array.isArray(point) || point.length < 2) continue;
            const ts = point[0];
            const val = point[1];
            if (ts >= cutoff && ts <= now + 5000 && Number.isFinite(val)) {
                if (val < min) min = val;
                if (val > max) max = val;
            }
        }

        if (!Number.isFinite(min) || !Number.isFinite(max)) {
            return fallbackRange;
        }
        return { min, max };
    }

    function createDynamicYRange(timeSeries) {
        return function dynamicYRange(range) {
            const visible = computeVisibleRange(timeSeries, range);
            let min = visible.min;
            let max = visible.max;

            if (!Number.isFinite(min) || !Number.isFinite(max)) {
                return { min: 0, max: 1 };
            }

            if (min === max) {
                const fallback = currentYPadding > 0
                    ? currentYPadding
                    : Math.max(Math.abs(min) * 0.1, 1);
                return { min: min - fallback, max: max + fallback };
            }

            if (currentYPadding > 0) {
                return { min: min - currentYPadding, max: max + currentYPadding };
            }

            const span = max - min;
            const pad = span * 0.05;
            return { min: min - pad, max: max + pad };
        };
    }

    /**
     * Verwirft veraltete Datenpunkte, um den Speicher im Dauerbetrieb stabil zu halten
     */
    function pruneOldData() {
        const keepMs = Math.max(timeWindowSeconds * 2 * 1000, 60000);
        const cutoff = Date.now() - keepMs;

        Object.values(signals).forEach(sig => {
            const ts = sig.timeSeries;
            if (!ts) return;

            if (typeof ts.dropOldData === 'function') {
                ts.dropOldData(cutoff, keepMs);
                return;
            }

            if (Array.isArray(ts.data) && ts.data.length > 0) {
                let firstKeepIdx = 0;
                while (firstKeepIdx < ts.data.length && ts.data[firstKeepIdx][0] < cutoff) {
                    firstKeepIdx++;
                }
                if (firstKeepIdx > 0) {
                    ts.data.splice(0, firstKeepIdx);
                }
            }
        });
    }

    /**
     * Berechnet millisPerPixel basierend auf der aktuellen Canvas-Breite und dem gewählten Zeitfenster
     */
    function updateTimeScale() {
        timeWindowSeconds = Number(timeWindowSelect.value);
        const totalMs = timeWindowSeconds * 1000;

        let millisPerLine = 10000;
        if (timeWindowSeconds <= 30) millisPerLine = 5000;
        else if (timeWindowSeconds <= 60) millisPerLine = 10000;
        else if (timeWindowSeconds <= 300) millisPerLine = 30000;
        else if (timeWindowSeconds <= 900) millisPerLine = 120000;
        else if (timeWindowSeconds <= 3600) millisPerLine = 600000;
        else if (timeWindowSeconds <= 43200) millisPerLine = 3600000;
        else millisPerLine = 7200000;

        Object.values(signals).forEach(sig => {
            const width = sig.canvas.clientWidth || sig.canvas.width || 800;
            sig.chart.options.millisPerPixel = totalMs / width;
            sig.chart.options.grid.millisPerLine = millisPerLine;
        });
    }

    /**
     * Passt die Canvas-Auflösung (Pixel) exakt an die dargestellte CSS-Größe an
     */
    function resizeCanvases() {
        Object.values(signals).forEach(sig => {
            if (!sig.visible) return;
            const rect = sig.canvas.parentElement.getBoundingClientRect();
            if (rect.width > 0) {
                sig.canvas.width = Math.floor(rect.width);
                sig.canvas.height = chartHeight;
            }
        });
        updateTimeScale();
    }

    /**
     * Erzeugt einen neuen Eintrag in der Seitenleiste (Checkbox)
     */
    function addSidebarItem(head, signalid) {
        if (Object.keys(sensorGroups).length === 0) {
            sensorListEl.innerHTML = '';
        }

        if (!sensorGroups[head.sensorid]) {
            const groupDiv = document.createElement('div');
            groupDiv.className = 'sensor-group';

            const titleDiv = document.createElement('div');
            titleDiv.className = 'sensor-group-title';
            titleDiv.textContent = head.sensorid;
            groupDiv.appendChild(titleDiv);

            sensorListEl.appendChild(groupDiv);
            sensorGroups[head.sensorid] = groupDiv;
        }

        const color = signalColors[head.nr % signalColors.length];
        const label = document.createElement('label');
        label.className = 'signal-item';

        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = true;

        const colorDot = document.createElement('span');
        colorDot.className = 'color-indicator';
        colorDot.style.backgroundColor = color;

        const textSpan = document.createElement('span');
        const unitStr = head.unit ? ` [${head.unit}]` : '';
        textSpan.textContent = `${head.elem} (${head.key})${unitStr}`;

        label.appendChild(checkbox);
        label.appendChild(colorDot);
        label.appendChild(textSpan);
        sensorGroups[head.sensorid].appendChild(label);

        checkbox.addEventListener('change', () => {
            setSignalVisibility(signalid, checkbox.checked);
        });

        return checkbox;
    }

    /**
     * Schaltet die Sichtbarkeit eines Charts um
     */
    function setSignalVisibility(signalid, isVisible) {
        const sig = signals[signalid];
        if (!sig) return;
        sig.visible = isVisible;
        sig.checkbox.checked = isVisible;
        if (isVisible) {
            sig.card.classList.remove('hidden');
            resizeCanvases();
        } else {
            sig.card.classList.add('hidden');
        }
    }

    /**
     * Erstellt Chart-Karte, Canvas, SmoothieChart und TimeSeries für ein Signal
     */
    function createSignalChart(head, signalid) {
        const baseSettings = (typeof smoothiesettings !== 'undefined' && smoothiesettings) ? smoothiesettings : {};
        const staticScale = hasStaticScale(baseSettings);

        const card = document.createElement('div');
        card.className = 'chart-card';

        const header = document.createElement('div');
        header.className = 'chart-header';

        const titleWrap = document.createElement('div');
        const titleSpan = document.createElement('span');
        titleSpan.className = 'chart-title';
        titleSpan.textContent = `${head.elem} (${head.key})`;

        const subSpan = document.createElement('span');
        subSpan.className = 'chart-subtitle';
        subSpan.textContent = `${head.sensorid}${head.unit ? ' • ' + head.unit : ''}`;

        const scaleSpan = document.createElement('span');
        scaleSpan.className = 'chart-subtitle';

        titleWrap.appendChild(titleSpan);
        titleWrap.appendChild(subSpan);
        titleWrap.appendChild(scaleSpan);

        const valueEl = document.createElement('div');
        valueEl.className = 'chart-value';
        valueEl.textContent = '--';

        header.appendChild(titleWrap);
        header.appendChild(valueEl);

        const canvasWrapper = document.createElement('div');
        canvasWrapper.className = 'canvas-wrapper';

        const canvas = document.createElement('canvas');
        canvas.height = chartHeight;
        canvasWrapper.appendChild(canvas);

        card.appendChild(header);
        card.appendChild(canvasWrapper);
        maindiv.appendChild(card);

        const checkbox = addSidebarItem(head, signalid);

        const timeSeries = new TimeSeries();
        const chartOptions = Object.assign({}, baseSettings, {
            maxDataSetLength: 86400
        });

        if (staticScale) {
            chartOptions.minValue = baseSettings.minValue;
            chartOptions.maxValue = baseSettings.maxValue;
            chartOptions.yRangeFunction = undefined;
        } else {
            chartOptions.minValue = undefined;
            chartOptions.maxValue = undefined;
            chartOptions.yRangeFunction = createDynamicYRange(timeSeries);
        }

        const chart = new SmoothieChart(chartOptions);
        chart.addTimeSeries(timeSeries, getTimeSeriesSettings(head.nr));

        const delay = (typeof streamtosettings !== 'undefined' && typeof streamtosettings.Delay === 'number')
            ? streamtosettings.Delay
            : 0;
        chart.streamTo(canvas, delay);

        const sig = {
            head,
            chart,
            timeSeries,
            card,
            canvas,
            checkbox,
            valueEl,
            scaleEl: scaleSpan,
            hasStaticScale: staticScale,
            visible: true
        };

        signals[signalid] = sig;
        scaleSpan.textContent = formatScaleLabel(sig);

        requestAnimationFrame(() => resizeCanvases());
    }

    function scheduleReconnect() {
        if (manualClose || reconnectTimer !== null) return;
        reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connectWebSocket();
        }, 3000);
    }

    /**
     * WebSocket-Verbindung aufbauen (inkl. dedupliziertem Reconnect)
     */
    function connectWebSocket() {
        if (reconnectTimer !== null) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }

        if (wsconnection && (wsconnection.readyState === WebSocket.OPEN || wsconnection.readyState === WebSocket.CONNECTING)) {
            return;
        }

        manualClose = false;
        const socket = new WebSocket(wsUrl);
        wsconnection = socket;

        socket.onopen = function () {
            if (wsconnection !== socket) return;
            wsStatusBadge.classList.add('connected');
            wsStatusText.textContent = 'Connected';
            debugEl.textContent = 'WebSocket-connection active.';
        };

        socket.onmessage = function (e) {
            if (wsconnection !== socket) return;
            if (typeof e.data !== 'string' || e.data.length === 0) return;

            if (e.data[0] === '#') {
                try {
                    const jsonStr = e.data.substring(2);
                    const head = JSON.parse(jsonStr);
                    const signalid = `${head.sensorid}#${head.nr}`;

                    if (!signals[signalid] && !sensorblacklist.includes(head.sensorid)) {
                        createSignalChart(head, signalid);
                    }
                } catch (err) {
                    console.error('Error while parsing metadata:', err, e.data);
                }
            } else {
                const sepIdx = e.data.indexOf(': ');
                if (sepIdx === -1) return;

                const sensor = e.data.substring(0, sepIdx);
                if (sensorblacklist.includes(sensor)) return;

                const dataArr = e.data.substring(sepIdx + 2).split(',');
                const timestamp = Number(dataArr[0]);
                if (!Number.isFinite(timestamp)) return;

                for (let i = 0; i < dataArr.length - 1; i++) {
                    const signalid = `${sensor}#${i}`;
                    const sig = signals[signalid];
                    if (sig) {
                        const val = Number(dataArr[i + 1]);
                        if (Number.isFinite(val)) {
                            sig.timeSeries.append(timestamp, val);

                            if (!isPaused && sig.visible) {
                                const unitStr = sig.head.unit ? ` ${sig.head.unit}` : '';
                                sig.valueEl.textContent = `${dataArr[i + 1]}${unitStr}`;
                            }
                        }
                    }
                }

                if (!isPaused) {
                    const dt = new Date(timestamp);
                    debugEl.textContent = `Last package (${sensor}): ${dt.toLocaleTimeString()} | Values: ${dataArr.slice(1).join(', ')}`;
                }
            }
        };

        socket.onclose = function () {
            if (wsconnection === socket) {
                wsconnection = null;
            }
            wsStatusBadge.classList.remove('connected');
            wsStatusText.textContent = 'Disconnected (Reconnect...)';
            scheduleReconnect();
        };

        socket.onerror = function (error) {
            console.error('WebSocket error:', error);
            // onclose folgt in der Regel automatisch; Reconnect wird dort dedupliziert angestoßen
        };
    }

    // --- Event-Listener für die UI-Steuerung ---

    timeWindowSelect.addEventListener('change', () => {
        updateTimeScale();
        pruneOldData();
    });

    heightSlider.addEventListener('input', () => {
        chartHeight = Number(heightSlider.value);
        heightValueEl.textContent = `${chartHeight}px`;
        resizeCanvases();
    });

    layoutSelect.addEventListener('change', () => {
        if (layoutSelect.value === 'single') {
            maindiv.classList.add('single-column');
        } else {
            maindiv.classList.remove('single-column');
        }
        resizeCanvases();
    });

    yPaddingSelect.addEventListener('change', () => {
        currentYPadding = Number(yPaddingSelect.value) || 0;
        updateScaleLabels();
    });

    interpolationSelect.addEventListener('change', () => {
        const mode = interpolationSelect.value;
        if (typeof smoothiesettings !== 'undefined' && smoothiesettings) {
            smoothiesettings.interpolation = mode;
        }
        Object.values(signals).forEach(sig => {
            sig.chart.options.interpolation = mode;
        });
    });

    pauseBtn.addEventListener('click', () => {
        isPaused = !isPaused;
        pauseBtn.classList.toggle('active', isPaused);
        pauseBtn.textContent = isPaused ? '▶ Continue' : '⏸ Pause';

        Object.values(signals).forEach(sig => {
            if (isPaused) {
                sig.chart.stop();
            } else {
                sig.chart.start();
            }
        });
    });

    selectAllBtn.addEventListener('click', () => {
        Object.keys(signals).forEach(id => setSignalVisibility(id, true));
    });

    selectNoneBtn.addEventListener('click', () => {
        Object.keys(signals).forEach(id => setSignalVisibility(id, false));
    });

    window.addEventListener('resize', resizeCanvases);

    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) {
            pruneOldData();
            resizeCanvases();
        }
    });

    window.addEventListener('beforeunload', () => {
        manualClose = true;
        if (reconnectTimer !== null) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
        if (wsconnection) {
            wsconnection.close();
        }
    });

    // Regelmäßiges Pruning für den Dauerbetrieb (alle 30 Sekunden)
    setInterval(pruneOldData, 30000);

    // Start
    connectWebSocket();
})();