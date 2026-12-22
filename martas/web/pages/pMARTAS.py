#!/usr/bin/env python

from magpy.stream import *
from magpy.core.methods import is_number
from magpy.opt import cred as mpcred
from martas.core import methods as mm
from martas import collector as mcoll
from martas.version import __version__
import dash
from dash import html, dash_table, dcc, Output, Input, State, callback
import dash_daq as daq
import dash_bootstrap_components as dbc
from plotly.subplots import make_subplots
from martas.app.monitor import _latestfile
from crontab import CronTab
import paho.mqtt
import paho.mqtt.client as mqtt
import threading
import socket
import ssl


"""
Required packages
dash
plotly
pip install dash_daq
"""


def _gauge_color(max_val, warn_ratio=0.75, crit_ratio=0.90):
    max_num = float(max_val) if max_val and float(max_val) > 0 else 100.0
    warn_cut = max_num * warn_ratio
    crit_cut = max_num * crit_ratio
    return {
        "gradient": True,
        "ranges": {
            "#3fb950": [0, warn_cut],
            "#eab308": [warn_cut, crit_cut],
            "#f85149": [crit_cut, max_num],
        },
    }


def _prepare_sensor_rows(rows, sort_mode="active_first"):
    enriched = []
    for r in rows or []:
        active_flag = str(r.get("Active", "")).lower() == "true"
        rank = 1 if active_flag else 0
        enriched.append({**r, "_active_rank": rank})
    if sort_mode == "active_first":
        enriched.sort(key=lambda x: (-x["_active_rank"], str(x.get("SensorID", ""))))
    elif sort_mode == "inactive_first":
        enriched.sort(key=lambda x: (x["_active_rank"], str(x.get("SensorID", ""))))
    return enriched


def _prepare_cron_rows(rows, sort_mode="active_first"):
    enriched = []
    for r in rows or []:
        is_enabled = str(r.get("enabled", "")).lower() == "true"
        has_log = bool(r.get("last log"))
        rank = 2 if (is_enabled and has_log) else (1 if is_enabled else 0)
        enriched.append({**r, "_active_rank": rank})
    if sort_mode == "active_first":
        enriched.sort(key=lambda x: (-x["_active_rank"], str(x.get("job", ""))))
    elif sort_mode == "inactive_first":
        enriched.sort(key=lambda x: (x["_active_rank"], str(x.get("job", ""))))
    return enriched


class MartasPage(object):
    def __init__(self, martasconfig=None, livedata=None):
        """
        DESCRIPTION
        The general martas class which is initiated when starting the martas page
        """
        print(" IMPORTANT: will not run correctly with debug = True on main")
        print("          : as debug will run flask twice which also starts two conflicting mqtt clients")
        self.debug = False
        if not livedata:
            livedata = {}
        if not martasconfig:
            mainpath = os.path.dirname(os.path.realpath(__file__))
            configpath = os.path.join(mainpath, "..", "..", "conf", "martas.cfg")
            webconfigpath = os.path.join(mainpath, "..", "..", "conf", "web.cfg")
        else:
            configpath = martasconfig
            webconfigpath = martasconfig
            self.debug = True

        cfg = mm.get_conf(configpath)
        webcfg = mm.get_conf(webconfigpath)
        self.logpath = os.path.dirname(cfg.get('logging'))
        self.sensorpath = cfg.get('sensorsconf')
        self.bufferpath = cfg.get('bufferdirectory')
        self.read_initial_buffer = True
        self.defaultpage = None
        if webcfg.get('defaultpage', 'martas') in ['martas', 'Martas', 'MARTAS', 'pMARTAS', 'homedirectory']:
            self.defaultpage = "/"
        self.srate = int(webcfg.get('refreshrate', 5))

        self.defaultheight = int(webcfg.get('defaultheight', 400))
        self.defaultduration = int(webcfg.get('defaultcoverage', 10))
        if self.defaultduration > 60:
            self.defaultduration = 60
        self.data2show = self.get_new_data()
        self.cfg = cfg
        self.livedata = livedata
        self.statusdict = {
            "mqtt": {"space": 400, "used": 150},
            "base": {"space": 100, "used": 100},
        }

        if webcfg.get('read_initial_buffer', False) in ['False', 'false', 'FALSE', False]:
            self.read_initial_buffer = False
        if webcfg.get('debug', False) in ['True', 'true', 'TRUE', True]:
            self.debug = True
        if self.read_initial_buffer:
            print("Using buffer to get initial data")
            for d in self.data2show:
                data, names, anames, sr, sensorid = self.extract_data(d, duration=self.defaultduration * 60)
                self.livedata[sensorid] = {'samplingrate': sr, 'names': names, 'allnames': anames, 'data': data}
        print("Display refresh rate: {} sec".format(self.srate))
        try:
            self.sl = self.get_sensors(debug=False)
            self.sensors_to_plot = self.get_sensors(debug=False)
        except Exception:
            self.sl, self.sensors_to_plot = [], []

        try:
            self.t1_stop = threading.Event()
            self.martas_live_monitor(debug=self.debug)
        except Exception:
            pass

    def get_sensors(self, debug=False):
        sl = []
        path = self.sensorpath
        sensorlistmain = mm.get_sensors(path, "")
        sensorlist = mm.get_sensors(path, "!")
        if len(sensorlist) > 0:
            sensorlistmain = [el for el in sensorlistmain if not el.get("sensorid", "").find("OW") > -1]
        for line in sensorlist:
            sl.append(line.get('sensorid', ''))
        sensorlist = mm.get_sensors(path, "?")
        if len(sensorlist) > 0:
            sensorlistmain = [el for el in sensorlistmain if not el.get("sensorid", "").find("ARDUINO") > -1]
        for line in sensorlist:
            sl.append(line.get('sensorid', ''))
        sensorlist = mm.get_sensors(path, "$")
        if len(sensorlist) > 0:
            sensorlistmain = [el for el in sensorlistmain if not el.get("name", "").find("MySQL") > -1]
        for line in sensorlist:
            sl.append(line.get('sensorid', ''))
        for line in sensorlistmain:
            sl.append(line.get('sensorid', ''))
        if debug:
            print("Activated sensors in sensors.cfg", sl)
        return sl

    def get_new_data(self, duration=600, debug=False):
        path = self.bufferpath
        data2show = []
        dirs = [x[0] for x in os.walk(path)]
        for d in dirs:
            ld = _latestfile(os.path.join(d, '*'), date=True)
            lf = _latestfile(os.path.join(d, '*'))
            if os.path.isfile(lf):
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                diff = (now - ld).total_seconds()
                if diff < duration / 2.:
                    data2show.append(lf)
        return data2show

    def get_sensor_table(self, duration=600, debug=False):
        sl = self.sl
        scols = ['SensorID', 'Components', 'Active']
        stable = []
        if len(sl) > 0:
            for s in sl:
                values = []
                active = False
                for d in sl:
                    if d.find(s) >= 0:
                        active = True
                        if self.livedata.get(d):
                            ndd = self.livedata.get(d)
                            for elem in ndd.get('allnames', ''):
                                values.append(str(elem))
                stable.append({'SensorID': s, 'Components': ",".join(values), 'Active': str(active)})
        return stable, scols

    def getspace(self, path="/srv"):
        statvfs = os.statvfs(path)
        total = (statvfs.f_frsize * statvfs.f_blocks / (1024. * 1024.))
        remain = (statvfs.f_frsize * statvfs.f_bavail / (1024. * 1024.))
        used = total - remain
        return total, used

    def get_storage_usage(self, debug=False):
        statusdict = self.statusdict
        atotal, aused = 0, 0
        mtotal, mused = 0, 0
        if self.bufferpath and os.path.exists(self.bufferpath):
            atotal, aused = self.getspace(path=self.bufferpath)
        if self.logpath:
            logpath = os.path.dirname(self.logpath)
            if os.path.exists(logpath):
                mtotal, mused = self.getspace(path=logpath)
        ad = statusdict.get('mqtt', {})
        if ad:
            ad["space"] = np.round(atotal / 1000., 0)
            ad["used"] = np.round(aused / 1000., 0)
        md = statusdict.get('base', {})
        if md:
            md["space"] = np.round(mtotal / 1000., 0)
            md["used"] = np.round(mused / 1000., 0)
        return statusdict

    def get_cron_jobs(self, debug=False):
        crontable = []
        mycron = CronTab(user=True)
        for job in mycron:
            cand = job.command or ""
            en = job.is_enabled()
            cl = cand.split()
            jobcommand = cl[1] if len(cl) > 1 else ""
            lf = ""
            ctime = ""
            if len(jobcommand) < 3 and len(cl) > 2:
                jobcommand = cl[2]
            jc = jobcommand.split("/")[-1]
            for el in cl:
                if ".log" in el:
                    te = el.split("/")
                    try:
                        dt = datetime.fromtimestamp(os.path.getctime(el))
                        ctime = dt.strftime("%Y-%m-%dT%H:%M:%S")
                    except Exception:
                        pass
                    lf = te[-1]
            crontable.append({"job": jc, "enabled": str(en), "logfile": lf, "last log": ctime})
        croncols = ["job", "enabled", "logfile", "last log"]
        return crontable, croncols

    def extract_data(self, f, duration=600, debug=False):
        stream = read(f, starttime=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=duration))
        if stream.samplingrate() < 0.99:
            stream = stream.filter()
        keys = stream._get_key_headers()
        data = {}
        names = []
        allnames = []
        data['time'] = stream.ndarray[0]
        for key in keys:
            name = stream.get_key_name(key)
            if key in DataStream().NUMKEYLIST and len(names) < 3:
                data[name] = stream._get_column(key)
                names.append(name)
            allnames.append(name)
        return data, names, allnames, stream.samplingrate(), stream.header.get("SensorID")

    def live_timer(self, client, stop_event):
        while not stop_event.is_set():
            stop_event.wait(self.srate)
        client.loop_stop()

    def martas_live_monitor(self, linelimit=36000, debug=False):
        values = []
        config = self.cfg
        broker = config.get("broker", "")
        martastopic = config.get("station", "").lower()
        port = config.get("mqttport", "")
        timeout = config.get("mqttdelay", "")
        credentials = config.get('mqttcredentials', "").strip()
        qos = config.get("mqttqos", "")
        user = config.get("user", "")
        password = config.get("password", "")
        martascert = config.get("mqttcert", "")
        martaspsk = config.get("mqttpsk", "")
        dbcred = ""

        def connectclient(broker='localhost', port=1883, timeout=60, credentials='', user='', password='',
                          qos=0, mqttcert="", mqttpsk="", mqttversion=2, destinationid='', debug=False):
            hostname = socket.gethostname()
            clientid = "{}{}{}".format(broker, hostname, destinationid)
            pahovers = paho.mqtt.__version__
            print(" paho-mqtt version ", pahovers)
            try:
                client = mqtt.Client(clientid, False)
            except Exception:
                try:
                    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=clientid)
                except Exception:
                    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id=clientid)

            if int(port) == 8883 and not mqttpsk:
                if mqttcert:
                    client.tls_set(ca_certs=mqttcert)
                else:
                    client.tls_set(ca_certs=None, certfile=None, keyfile=None, cert_reqs=ssl.CERT_REQUIRED,
                                   tls_version=ssl.PROTOCOL_TLS, ciphers=None)
            if int(port) in [8884, 8883] and mqttpsk:
                pskidentity = mpcred.lc(mqttpsk, 'user')
                pskpwd = mpcred.lc(mqttpsk, 'passwd')
                try:
                    context = mcoll.SSLPSKContext(ssl.PROTOCOL_TLSv1_2)
                    context.set_ciphers('PSK')
                    context.psk = bytes.fromhex(pskpwd)
                    context.identity = pskidentity.encode()
                    client.tls_set_context(context)
                except Exception:
                    print("PSK to be included")

            if credentials not in ['', '-']:
                if user in ['', None, 'None', '-']:
                    user = mpcred.lc(credentials, 'user')
                if password in ['', '-']:
                    password = mpcred.lc(credentials, 'passwd')
            if user not in ['', None, 'None', '-']:
                client.username_pw_set(user, password=password)
            client.on_connect = on_connect
            client.on_message = on_message
            client.connect(broker, port, timeout)
            return client

        def on_connect(client, userdata, flags, reason_code, properties=None):
            client.subscribe("{}/#".format(martastopic), qos)

        def on_message(client, userdata, msg):
            sensorid = "{}".format(msg.topic).replace("{}/".format(martastopic), '')[:-5]
            content = "{}".format(msg.topic)[-4:]
            payload = "{}".format(msg.payload.decode())
            if sensorid in self.sl:
                namelst = []
                sensorcont = self.livedata.get(sensorid, {})
                keys = sensorcont.get('SensorKeys', '').split(',')
                multi = sensorcont.get('Multipliers', '').split(',')
                els = sensorcont.get('SensorElements', '').split(',')
                uns = sensorcont.get('SensorUnits', '').split(',')
                pc = sensorcont.get('PackingCode', '')
                datacont = sensorcont.get('data', {})
                if content == 'meta':
                    if not keys or keys == ['']:
                        payloadlist1 = payload.split(sensorid)
                        payloadlist2 = payloadlist1[1].split()
                        sensorcont['SensorKeys'] = payloadlist2[0][1:-1]
                        sensorcont['SensorElements'] = payloadlist2[1][1:-1]
                        sensorcont['SensorUnits'] = payloadlist2[2][1:-1]
                        sensorcont['Multipliers'] = payloadlist2[3][1:-1]
                        sensorcont['PackingCode'] = payloadlist2[4]
                        keys = sensorcont.get('SensorKeys').split(',')
                        els = sensorcont.get('SensorElements').split(',')
                        uns = sensorcont.get('SensorUnits').split(',')
                        for i, el in enumerate(keys):
                            sensorcont[f"col-{el}"] = els[i]
                            sensorcont[f"unit-col-{el}"] = uns[i]
                elif content == 'dict':
                    payloadlist = payload.split(',')
                    for pl in payloadlist:
                        plc = pl.replace("\n", "").split(":")
                        sensorcont[plc[0]] = plc[1].replace('-', '')
                elif content == 'data' and len(keys) > 0 and keys != ['']:
                    payloadlist = payload.split(';')
                    for dataline in payloadlist:
                        datalist = dataline.split(',')
                        datalist = [int(el) if is_number(el) else el for el in datalist]
                        timel = [int(t) for t in datalist[:7]]
                        values.append(timel)
                        ti = list(datacont.get('time', []))
                        ti.append(datetime(*timel))
                        ti = ti[-linelimit:]
                        if len(ti) > 5 and not sensorcont.get("samplingrate", None):
                            sensorcont["samplingrate"] = np.median(np.diff(ti)).total_seconds()
                        datacont['time'] = np.asarray(ti)
                        if pc.endswith('6hL'):
                            sectimel = [int(t) for t in datalist[-7:]]
                            sti = list(datacont.get('sectime', []))
                            sti.append(datetime(*sectimel))
                            sti = sti[-linelimit:]
                            datacont['sectime'] = np.asarray(sti)
                        for i, k in enumerate(keys):
                            if k != "sectime" and k in DataStream().KEYLIST:
                                nam = els[i]
                                namelst.append(nam)
                                if k in DataStream().NUMKEYLIST:
                                    dat = list(datacont.get(nam, []))
                                    dat.append(float(datalist[7 + i]) / float(multi[i]))
                                    dat = dat[-linelimit:]
                                    datacont[nam] = np.asarray(dat)
                                else:
                                    dat = list(datacont.get(nam, []))
                                    dat.append(datalist[7 + i])
                                    dat = dat[-linelimit:]
                                    datacont[nam] = np.asarray(dat)
                    sensorcont['allnames'] = namelst
                    sensorcont['names'] = namelst[:3]
                    sensorcont['data'] = datacont
                self.livedata[sensorid] = sensorcont
            else:
                print("NEW SensorID: ", sensorid)
                self.sl.append(sensorid)

        mqttversion = int(config.get("mqttversion", 2))
        mqttcert = config.get("mqttcert", "")
        mqttpsk = config.get("mqttpsk", "")
        client = connectclient(
            broker, port, timeout, credentials, user, password, qos,
            mqttcert=mqttcert, mqttpsk=mqttpsk, mqttversion=mqttversion, destinationid=dbcred, debug=debug
        )
        t1 = threading.Thread(target=self.live_timer, args=(client, self.t1_stop))
        t1.start()
        client.loop_start()


configpath = None
tester = False
if tester:
    configpath = "/home/leon/.martas/conf/martas.cfg"

mapa = MartasPage(configpath)

statusdict = mapa.get_storage_usage(debug=False)
stable, scols = mapa.get_sensor_table()
ctable, ccols = mapa.get_cron_jobs(debug=False)
cron_columns = [{'id': c, 'name': c} for c in ccols]
sens_columns = [{'id': c, 'name': c} for c in scols]
initially_selected_rows = list(range(0, len(stable)))

dash.register_page(__name__, path=mapa.defaultpage, top_nav=True)

layout = html.Div(
    className="marcos-shell",
    children=[
        # Header
        html.Div(
            className="marcos-header",
            children=[
                html.Div([
                    html.Img(src='/assets/header.png', style={'height': '32px', 'marginRight': '10px'}),
                    html.Span('MARTAS Live Monitor', style={'fontWeight': '700', 'fontSize': '1.05rem'}),
                ], style={'display': 'flex', 'alignItems': 'center'}),
                html.Div([
                    html.Span('Sort:', style={'fontSize': '0.8rem', 'color': '#8b949e', 'marginRight': '6px'}),
                    dcc.Dropdown(
                        id='martas-sort-mode',
                        options=[
                            {'label': 'Active first', 'value': 'active_first'},
                            {'label': 'Inactive first', 'value': 'inactive_first'},
                            {'label': 'Default', 'value': 'default'},
                        ],
                        value='active_first',
                        clearable=False,
                        style={'width': '155px', 'color': '#0f1117', 'fontSize': '0.82rem'},
                    ),
                    dbc.Button(
                        "Expand Graph",
                        id="horizontal-collapse-button",
                        size="sm",
                        color="info",
                        outline=True,
                        n_clicks=0,
                    ),
                ], style={'display': 'flex', 'alignItems': 'center', 'gap': '8px'}),
            ],
        ),

        # Hauptbereich ohne Scrollen
        html.Div(
            id="martas-main-grid",
            className="martas-main-grid",
            children=[
                # Links oben: Setup
                html.Div(
                    className="marcos-card martas-collapse-pane",
                    children=[
                        html.Div("Setup", className="card-title"),
                        html.Div([
                            html.Span("Duration (min):", style={'fontSize': '0.78rem', 'color': '#8b949e'}),
                            dcc.Slider(
                                id='martas-durationslider', min=5, max=60, step=5,
                                value=mapa.defaultduration,
                                marks={10: '10', 30: '30', 60: '60'},
                            ),
                        ]),
                        html.Div([
                            html.Span("Height (px):", style={'fontSize': '0.78rem', 'color': '#8b949e'}),
                            dcc.Slider(
                                id='martas-heightslider', min=200, max=1000, step=25,
                                value=mapa.defaultheight,
                                marks={200: '200', 600: '600', 1000: '1000'},
                            ),
                        ]),
                    ],
                ),

                # Mitte: Live-Graph
                html.Div(
                    className="marcos-card martas-graph-pane",
                    children=[
                        html.Div("Live Stream", className="card-title"),
                        html.Div(
                            style={'flex': '1', 'minHeight': '0'},
                            children=dcc.Graph(
                                id='martas-live-graph',
                                animate=False,
                                config={'displayModeBar': False, 'responsive': True},
                                style={'height': '100%', 'width': '100%'},
                            ),
                        ),
                        dcc.Interval(id='martas-graph-update', interval=mapa.srate * 1000, n_intervals=0),
                    ],
                ),

                # Rechts oben: Buffer Gauge
                html.Div(
                    className="marcos-card martas-collapse-pane",
                    style={'alignItems': 'center', 'justifyContent': 'center'},
                    children=[
                        html.Div("Buffer Storage", className="card-title", style={'alignSelf': 'flex-start'}),
                        dcc.Interval('martas-gauge-update', interval=10 * mapa.srate * 1000, n_intervals=0),
                        daq.Gauge(
                            id='martas-buffer-gauge',
                            size=118,
                            showCurrentValue=True,
                            color=_gauge_color(statusdict['mqtt'].get('space')),
                            value=statusdict['mqtt'].get('used'),
                            label='Buffer [GB]',
                            max=statusdict['mqtt'].get('space'),
                            min=0,
                        ),
                    ],
                ),

                # Links unten: Sensoren-Tabelle
                html.Div(
                    className="marcos-card martas-collapse-pane",
                    children=[
                        html.Div("Sensors", className="card-title"),
                        dcc.Interval(id='martas-sensors-update', interval=5 * mapa.srate * 1000, n_intervals=0),
                        html.Div(
                            className="table-scroll",
                            children=dash_table.DataTable(
                                id='martas-sensors-table',
                                data=_prepare_sensor_rows(stable, "active_first"),
                                sort_action='native',
                                row_selectable="multi",
                                selected_rows=initially_selected_rows,
                                columns=sens_columns,
                                fixed_rows={'headers': True},
                                style_table={'height': '100%', 'overflowY': 'auto', 'overflowX': 'auto'},
                                style_cell={'minWidth': 80, 'padding': '4px 7px', 'fontSize': '0.78rem'},
                                style_cell_conditional=[
                                    {'if': {'column_id': c}, 'textAlign': 'left'} for c in ['SensorID', 'Components']
                                ],
                                style_header={'backgroundColor': '#161b22', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                                style_data={'backgroundColor': '#11141c', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                                style_data_conditional=[
                                    {'if': {'filter_query': '{Active} = "True"', 'column_id': 'Active'}, 'backgroundColor': 'rgba(63, 185, 80, 0.22)'},
                                    {'if': {'filter_query': '{Active} = "False"', 'column_id': 'Active'}, 'backgroundColor': 'rgba(248, 81, 73, 0.22)'},
                                ],
                            ),
                        ),
                    ],
                ),

                # Rechts unten: Config & About
                html.Div(
                    className="marcos-card martas-collapse-pane",
                    style={'overflowY': 'auto'},
                    children=[
                        html.Div("Configuration", className="card-title"),
                        html.Div(id='martas-live-update-config', style={'fontSize': '0.76rem', 'marginBottom': '8px'}),
                        html.Div(f"MARTAS v{__version__}", style={'fontWeight': '600', 'fontSize': '0.78rem'}),
                        html.Div("Leonhardt, Bailey, Mandl, Kompein, Arneitz, Haberle", style={'fontSize': '0.72rem', 'color': '#8b949e'}),
                        html.Div([
                            html.A('GitHub', href='https://github.com/geomagpy/MARTAS', style={'color': '#38bdf8', 'marginRight': '10px'}),
                            html.A('Manual', href='https://github.com/geomagpy/MARTAS?tab=readme-ov-file#martas', style={'color': '#38bdf8'}),
                        ], style={'fontSize': '0.74rem', 'marginTop': '4px'}),
                    ],
                ),
            ],
        ),

        # Untere Leiste: Cron-Tabelle kompakt
        html.Div(
            className="marcos-card",
            style={'maxHeight': '160px'},
            children=[
                html.Div("Scheduled Jobs", className="card-title"),
                dcc.Interval('martas-cron-update', interval=10 * mapa.srate * 1000, n_intervals=0),
                html.Div(
                    className="table-scroll",
                    children=dash_table.DataTable(
                        id='martas-cron-table',
                        data=_prepare_cron_rows(ctable, "active_first"),
                        columns=cron_columns,
                        sort_action='native',
                        fixed_rows={'headers': True},
                        style_table={'height': '100%', 'overflowY': 'auto', 'overflowX': 'auto'},
                        style_cell={'minWidth': 85, 'padding': '4px 7px', 'fontSize': '0.78rem'},
                        style_header={'backgroundColor': '#161b22', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                        style_data={'backgroundColor': '#11141c', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                        style_data_conditional=[
                            {'if': {'filter_query': '{enabled} = "False"', 'column_id': 'enabled'}, 'backgroundColor': 'rgba(234, 179, 8, 0.2)', 'color': '#fde047'},
                        ],
                    ),
                ),
            ],
        ),
    ],
)


@callback(
    Output("martas-main-grid", "className"),
    Output("horizontal-collapse-button", "children"),
    Input("horizontal-collapse-button", "n_clicks"),
)
def toggle_expand_graph(n):
    if n and n % 2 == 1:
        return "martas-main-grid graph-expanded", "Restore Grid"
    return "martas-main-grid", "Expand Graph"


@callback(
    Input('martas-sensors-table', "derived_virtual_data"),
    Input('martas-sensors-table', "derived_virtual_selected_rows"),
)
def update_selected_sensors(rows, derived_virtual_selected_rows):
    if derived_virtual_selected_rows is None:
        derived_virtual_selected_rows = []
    if rows:
        mapa.sensors_to_plot = [rows[i].get('SensorID', '') for i in derived_virtual_selected_rows if i < len(rows)]


@callback(
    Output('martas-live-update-config', 'children'),
    Input('martas-gauge-update', 'n_intervals'),
)
def update_config(n):
    return [
        html.Div(f"Station: {mapa.cfg.get('station')}"),
        html.Div(f"Broker: {mapa.cfg.get('broker')}"),
        html.Div(f"Buffer: {mapa.cfg.get('bufferdirectory')}"),
    ]


@callback(
    Output('martas-sensors-table', 'data'),
    Output('martas-sensors-table', 'columns'),
    Input('martas-sensors-update', 'n_intervals'),
    Input('martas-sort-mode', 'value'),
)
def martas_update_table(n, sort_mode):
    stable_now, scols_now = mapa.get_sensor_table()
    return _prepare_sensor_rows(stable_now, sort_mode), [{'id': c, 'name': c} for c in scols_now]


@callback(
    Output('martas-buffer-gauge', 'value'),
    Output('martas-buffer-gauge', 'max'),
    Output('martas-buffer-gauge', 'color'),
    Input('martas-gauge-update', 'n_intervals'),
)
def martas_update_gauge_status(n):
    status_now = mapa.get_storage_usage(debug=False)
    mqtt_info = status_now.get('mqtt', {})
    max_val = mqtt_info.get('space')
    return mqtt_info.get('used'), max_val, _gauge_color(max_val)


@callback(
    Output('martas-cron-table', 'data'),
    Output('martas-cron-table', 'columns'),
    Input('martas-cron-update', 'n_intervals'),
    Input('martas-sort-mode', 'value'),
)
def martas_update_cron(n, sort_mode):
    ctable_now, ccols_now = mapa.get_cron_jobs()
    return _prepare_cron_rows(ctable_now, sort_mode), [{'id': c, 'name': c} for c in ccols_now]


@callback(
    Output('martas-live-graph', 'figure'),
    Input('martas-graph-update', 'n_intervals'),
    Input('martas-heightslider', 'value'),
    Input('martas-durationslider', 'value'),
    prevent_initial_call=True,
)
def martas_update_graph(n, hvalue, duration):
    cov = int(duration) * 60
    all_names = []
    for el in mapa.livedata:
        if el in mapa.sensors_to_plot:
            sensdict = mapa.livedata.get(el, {})
            if sensdict.get('samplingrate', None):
                all_names.extend(sensdict.get('names', []))

    if not all_names:
        return go.Figure()

    fig = make_subplots(rows=len(all_names), cols=1, vertical_spacing=0.1)
    fig.update_layout(
        template='plotly_dark',
        paper_bgcolor='#11141c',
        plot_bgcolor='#11141c',
        height=int(hvalue),
        margin={'l': 42, 'r': 14, 'b': 22, 't': 10},
        legend={'x': 0, 'y': 1, 'xanchor': 'left'},
    )
    fig.update_xaxes(showline=True, linecolor='#2d333b', gridcolor='rgba(255,255,255,0.07)')
    fig.update_yaxes(showline=True, linecolor='#2d333b', gridcolor='rgba(255,255,255,0.07)')

    row_idx = 0
    for f in mapa.livedata:
        if f in mapa.sensors_to_plot:
            ndd = mapa.livedata[f]
            sr = ndd.get('samplingrate', None)
            amount = int(cov / sr) if sr else cov
            data = ndd.get('data') or {}
            names = ndd.get('names') or []
            for name in names:
                row_idx += 1
                fig.add_trace(
                    {
                        'x': data['time'][-amount:],
                        'y': data[name][-amount:],
                        'name': name,
                        'mode': 'lines+markers',
                        'type': 'scatter',
                        'line': {'color': '#38bdf8', 'width': 2},
                        'marker': {'size': 4},
                    },
                    row_idx,
                    1,
                )

    return fig