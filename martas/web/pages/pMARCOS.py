#!/usr/bin/env python

from magpy.stream import *
from martas.version import __version__
import martas.core.methods as mm
import dash
from dash import html, dash_table, dcc, Output, Input, callback
import dash_daq as daq
from plotly.subplots import make_subplots
from martas.app.monitor import _latestfile
import random
from crontab import CronTab
import psutil
from pathlib import Path
import numpy as np

"""
DESCRIPTION:
a visual summary of a MARCOS server contains:
- table of sensorIDs plus datatables and actuality
  i.e. LEMI025_22_0004   |     | _0001 (green), _0002(green) |  location: StationID, PierID
- collect processes (list of collector processes) and health state
  i.e. PROMETHEUS |  status  | sensorA (green), sensorB (green) | location: StationID, PierID
- collect external data source data actuality (list of collector processes) and health state
  i.e. GOES17 |  green |  dataset  | source location
- a general health state section
  i.e. MARCOS on, essential jobs on green, secondary jobs on green, SUCCESS in all scheduled jobs
  accessibility of Hohe Warte
- status of scheduler and time to next job running
- Status Lamps for important thresholds
- local storage space (gauge)
- selection of three timeseries live plots with component selection
- group, type, element selector with current values (LED) and activity status

Required packages
dash
plotly
pip install dash_daq
"""

# Configuration information
mainpath = os.path.dirname(os.path.realpath(__file__))
configpath = os.path.join(mainpath, "..", "..", "conf", "archive.cfg")
webconfigpath = os.path.join(mainpath, "..", "..", "conf", "web.cfg")

# Read configuration data and initialize amount of plots
cfg = mm.get_conf(configpath)
webcfg = mm.get_conf(webconfigpath)
archivepath = cfg.get('archivepath')
logpath = cfg.get('logpath')
dbcred = cfg.get('dbcredentials')

tester = False
if tester:
    print(cfg)
    archivepath = "/srv"
    logpath = "/home/leon/.martas/log"
    dbcred = 'cobsdb'
    configpath = "/home/leon/.martas/conf/archive.cfg"

# import a webpage config: darkmode, defaultpage, default limits, displayrate, read file first
defaultpage = None
debug = False
if webcfg.get('defaultpage', 'martas') in ['marcos', 'Marcos', 'MARCOS', 'pMARCOS']:
    defaultpage = "/"
srate = int(webcfg.get('refreshrate', 5))
read_initial_buffer = webcfg.get('read_initial_buffer', False)
if isinstance(read_initial_buffer, str):
    read_initial_buffer = read_initial_buffer.lower() == 'true'
if webcfg.get('debug', False) in ['True', 'true', 'TRUE', True]:
    debug = True

statusdict = {
    "archive": {"space": 400, "used": 150, "cronenabled": False, "active": False, "logstatus": False},
    "monitor": {"space": 100, "used": 100, "cronenabled": False, "active": False, "logstatus": False},
    "database": {"space": 300, "used": 250, "cronenabled": False, "active": False, "logstatus": False},
}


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


def get_datainfo_from_db(cred='cobsdb', debug=False):
    """
    DESCRIPTION
        select all datatables from database, check DATAINFO, check contents
    RETURNS
        dictionary with DataID, SensorID, datatable ok, DATAINFO ok, last input, first input, StationID, PierID
    """
    db = mm.connect_db(cred, False, False)
    if db:
        dbd = statusdict.get('database', {})
        dbd['active'] = True
        statusdict['database'] = dbd

    def _analyse_columns(colsstr, unitsstr):
        usedkeys, components, counits = [], [], []
        cols, units = [], []
        if colsstr:
            cols = colsstr.split(",")
        if unitsstr:
            units = unitsstr.split(",")
        allkeys = DataStream().KEYLIST
        for i, co in enumerate(cols):
            if co:
                components.append(co)
                if i < len(units):
                    counits.append(units[i])
                usedkeys.append(allkeys[i + 1])
        return usedkeys, components, counits

    def _get_column_names(tablename):
        keys = []
        sql = "SELECT * FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = '{}'".format(tablename)
        cursor = db.db.cursor()
        db._executesql(cursor, sql)
        n = cursor.fetchall()
        for l in n:
            keys.append(l[3])
        if len(keys) > 1:
            return keys[1:]
        return []

    result = {}
    missingdatainfo = []
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    if db:
        output = db.select('DataID,SensorID,StationID,ColumnContents,ColumnUnits,DataPier', 'DATAINFO')
        for elem in output:
            usedkeys, components, units = _analyse_columns(elem[3], elem[4])
            result[elem[0]] = {
                "SensorID": elem[1],
                "StationID": elem[2],
                "PierID": elem[5],
                "DataKeys": usedkeys,
                "DataElements": components,
                "DataUnits": units,
                "TableExists": False,
                "DataInfoExists": True,
                "FirstInput": None,
                "LastInput": None,
                "Actual": 0,
            }
        sql = "SHOW TABLES"
        cursor = db.db.cursor()
        db._executesql(cursor, sql)
        n = cursor.fetchall()
        for elem in n:
            tablename = elem[0]
            if tablename.count("_") == 3:
                cont = result.get(tablename, None)
                if cont:
                    cont["TableExists"] = True
                    result[tablename] = cont
                else:
                    missingdatainfo.append(tablename)
        for elem in missingdatainfo:
            keys = _get_column_names(elem)
            if len(keys) > 0:
                result[elem] = {
                    "SensorID": elem[:-5],
                    "StationID": "",
                    "PierID": "",
                    "DataKeys": keys,
                    "TableExists": True,
                    "DataInfoExists": False,
                    "FirstInput": None,
                    "LastInput": None,
                    "Actual": 0,
                }
            elif debug:
                print("ERROR with table {}: no data keys".format(elem))

        for elem in result:
            cont = result.get(elem)
            if cont.get("TableExists"):
                try:
                    l = db.get_lines(elem, 1)
                    cont['LastInput'] = l.end()
                    diff = (now - l.end()).total_seconds()
                    if diff < 3600:
                        cont["Actual"] = 2
                    elif diff < 87000:
                        cont["Actual"] = 1
                    cont['TimeDiff'] = diff
                    result[elem] = cont
                except Exception:
                    if debug:
                        print("ERROR with get_lines in table {}".format(elem))

        if debug:
            print("Summary", result)
        return result
    return {}


def convert_datainfo_to_datatable(result, debug=False):
    if not result:
        result = {}
    table = []
    dtable = []
    sidtab = []
    for elem in result:
        cont = result.get(elem)
        sid = cont.get("SensorID")
        did = elem[-5:]
        if sid in sidtab:
            line = [s for s in table if s[0] == sid][0]
            if debug:
                print("found existing line", line)
            if cont.get("Actual") > line[1]:
                line[1] = cont.get("Actual")
            line[2].append(did)
        else:
            table.append([sid, cont.get("Actual"), [did], cont.get("StationID"), cont.get("PierID")])
        sidtab.append(sid)

    for line in table:
        dtable.append({
            "SensorID": line[0],
            "Actual": line[1],
            "DataIDs": ",".join(line[2]),
            "StationID": line[3],
            "PierID": line[4],
        })
    dcols = ["SensorID", "Actual", "DataIDs", "StationID", "PierID"]
    return dtable, dcols


def convert_datainfo_to_idtable(result, debug=False):
    dtable = []
    for elem in (result or {}):
        cont = result.get(elem)
        comps = list(cont.get("DataElements", []))
        if len(comps) > 8:
            comps = comps[:8]
            comps.append("...")
        dtable.append({
            "DataID": elem,
            "in DATAINFO": str(cont.get("DataInfoExists")),
            "Data table": str(cont.get("TableExists")),
            "Actual": cont.get("Actual"),
            "Components": ",".join(comps),
        })
    dcols = ["DataID", "in DATAINFO", "Data table", "Actual", "Components"]
    return dtable, dcols


def get_graph_options(result, actualcrit=1):
    if not result:
        return [], None
    dataoptions = [
        elem for elem, cont in result.items()
        if cont.get("Actual", 0) >= actualcrit
    ]
    datavalue = random.choice(dataoptions) if dataoptions else None
    return dataoptions, datavalue


def get_graph_keys(tablename, result):
    if not tablename or not result or tablename not in result:
        return [], None
    cont = result.get(tablename)
    keys = cont.get("DataKeys", [])
    if not keys:
        return [], None
    units = cont.get("DataUnits", [])
    comps = cont.get("DataElements", [])
    opt = []
    for i, key in enumerate(keys):
        if i < len(comps) and comps[i]:
            if i < len(units) and units[i]:
                label = "{} [{}]".format(comps[i], units[i])
            else:
                label = "{}".format(comps[i])
        else:
            label = "{}".format(key)
        opt.append({'label': label, 'value': key})
    return opt, random.choice(keys)


def get_data(datatable, keys, datainfo=None, duration=60, cred="cobsdb"):
    mydata = {}
    names = []
    db = mm.connect_db(cred, False, False)
    stream = db.get_lines(datatable, 36000)
    endtime = stream.timerange()[1]
    stream = stream.trim(starttime=endtime - timedelta(minutes=duration), endtime=endtime)
    mydata['time'] = stream.ndarray[0]
    for key in keys:
        mydata[key] = stream._get_column(key)
        names.append(key)
    return mydata, names


def getspace(path="/srv"):
    statvfs = os.statvfs(path)
    total = (statvfs.f_frsize * statvfs.f_blocks / (1024. * 1024.))
    remain = (statvfs.f_frsize * statvfs.f_bavail / (1024. * 1024.))
    used = total - remain
    return total, used


def get_storage_usage(statusdict=None, cred="cobsdb", archivepath="", logpath="", debug=False):
    if not statusdict:
        statusdict = {}
    txt = ""
    dbused = 0
    db = mm.connect_db(cred, False, False)
    if db:
        txt = db.info(destination='stdout', level='full')
    if txt:
        dbused = txt.split()[-1]
    dbmax = 30.0
    atotal, aused = 0, 0
    mtotal, mused = 0, 0
    if archivepath and os.path.exists(archivepath):
        atotal, aused = getspace(path=archivepath)
    if logpath:
        log_dir = os.path.dirname(logpath)
        if os.path.exists(log_dir):
            mtotal, mused = getspace(path=log_dir)
    ad = statusdict.get('archive', {})
    if ad:
        ad["space"] = np.round(atotal / 1000., 0)
        ad["used"] = np.round(aused / 1000., 0)
    md = statusdict.get('monitor', {})
    if md:
        md["space"] = np.round(mtotal / 1000., 0)
        md["used"] = np.round(mused / 1000., 0)
    if debug:
        print("SPACE", atotal, aused)
        print("SPACE", mtotal, mused)
    dd = statusdict.get('database', {})
    if dd:
        dd["space"] = dbmax
        dd["used"] = float(dbused)
    return statusdict


def get_pid(name):
    for proc in psutil.process_iter(attrs=["pid", "name", "exe", "cmdline"]):
        cmdline = proc.info.get('cmdline')
        if isinstance(cmdline, (list, tuple)) and any(name in cmd for cmd in cmdline):
            return proc.pid
    return 0


def get_cron_jobs(statusdict=None, cred="cobsdb", archivepath="", logpath="", debug=False):
    if not statusdict:
        statusdict = {}

    statusdict = get_storage_usage(
        statusdict, cred=cred, archivepath=archivepath, logpath=logpath, debug=False
    )
    crontable = []
    marcoslist = []

    mycron = CronTab(user=True)
    for job in mycron:
        comm = job.comment or ""
        cand = job.command or ""
        en = job.is_enabled()
        cl = cand.split()
        if "Running MARCOS" in comm:
            logstatus = False
            active = False
            k = comm.replace("Running MARCOS process ", "").strip()
            pidname = Path(cl[2]).stem if len(cl) > 2 else k
            p = get_pid(pidname)
            if p > 0:
                active = True
            for el in cl:
                if ".log" in el:
                    try:
                        os.path.getctime(el)
                        logstatus = True
                    except Exception:
                        pass
            statusdict[k] = {"cronenabled": en, "active": active, "logstatus": logstatus}
            marcoslist.append(k)
        else:
            logstatus = False
            active = False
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
                        logstatus = True
                        if dt > datetime.now() - timedelta(days=8):
                            active = True
                        ctime = dt.strftime("%Y-%m-%dT%H:%M:%S")
                    except Exception:
                        logstatus = False
                        active = False
                    jn = jc.split(".")[0]
                    if jn in ["archive", "monitor"]:
                        jnstat = statusdict.get(jn, {})
                        jnstat.update({"cronenabled": en, "active": active, "logstatus": logstatus})
                        statusdict[jn] = jnstat
                    elif jn in ["db_truncate"]:
                        dbstat = statusdict.get("database", {})
                        dbstat.update({"cronenabled": en, "logstatus": logstatus})
                        statusdict["database"] = dbstat
                    lf = te[-1]
            crontable.append({"job": jc, "enabled": str(en), "logfile": lf, "last log": ctime})
    croncols = ["job", "enabled", "logfile", "last log"]
    return crontable, croncols, marcoslist, statusdict


def _broker_card_html(statusdict, broker_name):
    info = statusdict.get(broker_name, {})
    active = bool(info.get('active'))
    enabled = bool(info.get('cronenabled'))
    log_ok = bool(info.get('logstatus'))

    def _dot(flag):
        return html.Span(className='dot ok' if flag else 'dot bad')

    return html.Div(
        className=f"broker-tile {'is-active' if active else ''}",
        children=[
            html.Div(broker_name, className='broker-name', title=broker_name),
            html.Div(className='status-row', children=[_dot(active), html.Span('active')]),
            html.Div(className='status-row', children=[_dot(enabled), html.Span('scheduled')]),
            html.Div(className='status-row', children=[_dot(log_ok), html.Span('log status')]),
        ],
    )


def _service_rows_html(prefix, label, info):
    on_c = '#3fb950'
    off_c = '#f85149'
    return html.Div(
        className='core-box',
        children=[
            html.Div(label, style={'fontWeight': '700', 'marginBottom': '4px'}),
            html.Div(className='status-row', children=[
                daq.Indicator(id=f'{prefix}-active', value=True, size=9, color=on_c if info.get('active') else off_c),
                html.Span('active'),
            ]),
            html.Div(className='status-row', children=[
                daq.Indicator(id=f'{prefix}-enabled', value=True, size=9, color=on_c if info.get('cronenabled') else off_c),
                html.Span('cron'),
            ]),
            html.Div(className='status-row', children=[
                daq.Indicator(id=f'{prefix}-log', value=True, size=9, color=on_c if info.get('logstatus') else off_c),
                html.Span('log'),
            ]),
        ],
    )


def _prepare_cron_rows(crontable, sort_mode='active_first'):
    rows = []
    for r in crontable:
        is_enabled = str(r.get('enabled', '')).lower() == 'true'
        has_log = bool(r.get('last log'))
        rank = 2 if (is_enabled and has_log) else (1 if is_enabled else 0)
        rows.append({**r, '_active_rank': rank})
    if sort_mode == 'active_first':
        rows.sort(key=lambda x: (-x['_active_rank'], x.get('job', '')))
    elif sort_mode == 'inactive_first':
        rows.sort(key=lambda x: (x['_active_rank'], x.get('job', '')))
    return rows


def _prepare_sensor_rows(rows, sort_mode='active_first'):
    enriched = []
    for r in rows:
        try:
            actual_num = int(r.get('Actual', 0))
        except (TypeError, ValueError):
            actual_num = 0
        enriched.append({**r, 'Actual': actual_num})
    if sort_mode == 'active_first':
        enriched.sort(key=lambda x: (-x['Actual'], str(x.get('SensorID') or x.get('DataID') or '')))
    elif sort_mode == 'inactive_first':
        enriched.sort(key=lambda x: (x['Actual'], str(x.get('SensorID') or x.get('DataID') or '')))
    return enriched


# Initial load
result = get_datainfo_from_db(cred=dbcred, debug=debug)
dtable, dcols = convert_datainfo_to_datatable(result)
dataoptions, datavalue = get_graph_options(result)
keyoptions, keyvalue = get_graph_keys(datavalue, result)
crontable, croncols, marcoslist, statusdict = get_cron_jobs(
    statusdict=statusdict, cred=dbcred, archivepath=archivepath, logpath=logpath, debug=debug
)

dash.register_page(__name__, path=defaultpage, top_nav=True)

layout = html.Div(
    className='marcos-shell',
    children=[
        # Header
        html.Div(
            className='marcos-header',
            children=[
                html.Div([
                    html.Img(src='/assets/header.png', style={'height': '32px', 'marginRight': '10px'}),
                    html.Span('MARCOS Monitor', style={'fontWeight': '700', 'fontSize': '1.05rem'}),
                ], style={'display': 'flex', 'alignItems': 'center'}),
                html.Div([
                    html.Span('Sort:', style={'fontSize': '0.8rem', 'color': '#8b949e', 'marginRight': '6px'}),
                    dcc.Dropdown(
                        id='table-sort-mode',
                        options=[
                            {'label': 'Active first', 'value': 'active_first'},
                            {'label': 'Inactive first', 'value': 'inactive_first'},
                            {'label': 'Default', 'value': 'default'},
                        ],
                        value='active_first',
                        clearable=False,
                        style={'width': '155px', 'color': '#0f1117', 'fontSize': '0.82rem'},
                    ),
                ], style={'display': 'flex', 'alignItems': 'center'}),
            ],
        ),

        # Broker-Leiste (beliebig viele, kompakte Höhe im Kiosk-Layout)
        html.Div(
            className='marcos-card',
            children=[
                html.Div('MARCOS Brokers', className='card-title'),
                html.Div(id='marcos-brokers-grid', className='marcos-grid'),
            ],
        ),

        # Hauptbereich: Graph + Services/Gauges
        html.Div(
            className='main-split',
            children=[
                html.Div(
                    className='marcos-card',
                    children=[
                        html.Div([
                            dcc.Dropdown(dataoptions, datavalue, id='data-dropdown', clearable=False,
                                         style={'minWidth': '210px', 'color': '#0f1117', 'fontSize': '0.82rem'}),
                            dcc.Dropdown(keyoptions, keyvalue, id='key-dropdown', clearable=False,
                                         style={'minWidth': '170px', 'color': '#0f1117', 'fontSize': '0.82rem'}),
                            html.Div([
                                html.Span('Min:', style={'fontSize': '0.78rem', 'color': '#8b949e'}),
                                dcc.Slider(id='durationslider', min=5, max=60, step=5, value=10,
                                           marks={10: '10', 30: '30', 60: '60'}),
                            ], style={'width': '170px'}),
                            html.Div([
                                html.Span('H:', style={'fontSize': '0.78rem', 'color': '#8b949e'}),
                                dcc.Slider(id='heightslider', min=200, max=700, step=25, value=360,
                                           marks={200: '200', 450: '450', 700: '700'}),
                            ], style={'width': '170px'}),
                        ], style={'display': 'flex', 'flexWrap': 'wrap', 'gap': '10px', 'alignItems': 'center', 'marginBottom': '6px'}),
                        html.Div(
                            style={'flex': '1', 'minHeight': '0'},
                            children=dcc.Graph(
                                id='live-graph',
                                animate=False,
                                config={'displayModeBar': False, 'responsive': True},
                                style={'height': '100%', 'width': '100%'},
                            ),
                        ),
                        dcc.Interval(id='graph-update', interval=srate * 1000, n_intervals=0),
                    ],
                ),
                html.Div(
                    className='side-stack',
                    children=[
                        html.Div(
                            className='marcos-card',
                            children=[
                                html.Div('Core Services', className='card-title'),
                                html.Div(id='core-services-strip', className='core-strip'),
                            ],
                        ),
                        html.Div(
                            className='marcos-card',
                            children=[
                                html.Div('Storage', className='card-title'),
                                html.Div(className='gauge-grid', children=[
                                    daq.Gauge(
                                        id='db-gauge', units='GB', size=96, label='DB',
                                        value=statusdict['database'].get('used'),
                                        max=statusdict['database'].get('space'), min=0,
                                        showCurrentValue=True,
                                        color=_gauge_color(statusdict['database'].get('space')),
                                    ),
                                    daq.Gauge(
                                        id='base-gauge', units='GB', size=96, label='Base',
                                        value=statusdict['monitor'].get('used'),
                                        max=statusdict['monitor'].get('space'), min=0,
                                        showCurrentValue=True,
                                        color=_gauge_color(statusdict['monitor'].get('space')),
                                    ),
                                    daq.Gauge(
                                        id='archive-gauge', units='GB', size=96, label='Archive',
                                        value=statusdict['archive'].get('used'),
                                        max=statusdict['archive'].get('space'), min=0,
                                        showCurrentValue=True,
                                        color=_gauge_color(statusdict['archive'].get('space')),
                                    ),
                                ]),
                                dcc.Interval(id='gauge-update', interval=60 * 1000, n_intervals=0),
                            ],
                        ),
                    ],
                ),
            ],
        ),

        # Untere Zeile: Tabellen + Kompakte Config
        html.Div(
            className='bottom-split',
            children=[
                html.Div(
                    className='marcos-card',
                    children=[
                        html.Div('Scheduled Jobs', className='card-title'),
                        html.Div(
                            className='table-scroll',
                            children=dash_table.DataTable(
                                id='cron-table',
                                data=_prepare_cron_rows(crontable),
                                columns=[{'id': c, 'name': c} for c in croncols],
                                sort_action='native',
                                fixed_rows={'headers': True},
                                style_table={'height': '100%', 'overflowY': 'auto', 'overflowX': 'auto'},
                                style_cell={'padding': '4px 7px', 'fontSize': '0.78rem', 'minWidth': '80px'},
                                style_header={'backgroundColor': '#161b22', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                                style_data={'backgroundColor': '#11141c', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                                style_data_conditional=[
                                    {'if': {'filter_query': '{enabled} = "False"'}, 'backgroundColor': 'rgba(234, 179, 8, 0.16)', 'color': '#fde047'},
                                ],
                            ),
                        ),
                    ],
                ),
                html.Div(
                    className='marcos-card',
                    children=[
                        html.Div([
                            html.Span('Sensors / Records', className='card-title', style={'marginBottom': '0'}),
                            dcc.Dropdown(
                                ['Sensors', 'Data records'], 'Sensors',
                                id='sensor-dropdown', clearable=False,
                                style={'width': '150px', 'color': '#0f1117', 'fontSize': '0.78rem'},
                            ),
                        ], style={'display': 'flex', 'justifyContent': 'space-between', 'alignItems': 'center', 'marginBottom': '6px'}),
                        html.Div(
                            className='table-scroll',
                            children=dash_table.DataTable(
                                id='sensors-table',
                                data=_prepare_sensor_rows(dtable),
                                columns=[{'id': c, 'name': c} for c in dcols],
                                sort_action='native',
                                fixed_rows={'headers': True},
                                style_table={'height': '100%', 'overflowY': 'auto', 'overflowX': 'auto'},
                                style_cell={'padding': '4px 7px', 'fontSize': '0.78rem', 'minWidth': '80px'},
                                style_header={'backgroundColor': '#161b22', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                                style_data={'backgroundColor': '#11141c', 'color': '#e6edf3', 'border': '1px solid #2d333b'},
                                style_data_conditional=[
                                    {'if': {'filter_query': '{Actual} = 0'}, 'backgroundColor': 'rgba(248, 81, 73, 0.18)', 'color': '#fca5a5'},
                                    {'if': {'filter_query': '{Actual} = 2'}, 'backgroundColor': 'rgba(63, 185, 80, 0.14)'},
                                ],
                            ),
                        ),
                    ],
                ),
                html.Div(
                    className='marcos-card',
                    children=[
                        html.Div('Configuration', className='card-title'),
                        html.Div(id='live-update-config', style={'fontSize': '0.78rem', 'overflowY': 'auto'}),
                    ],
                ),
            ],
        ),

        # Footer
        html.Div(
            className='marcos-footer',
            children=[
                html.Span(f'MARCOS v{__version__} • Leonhardt, Bailey, Mandl'),
                html.Span(f'Archive: {archivepath}'),
                html.Span([
                    html.A('MARTAS', href='https://github.com/geomagpy/MARTAS', style={'color': '#38bdf8', 'marginRight': '10px'}),
                    html.A('MagPy', href='https://github.com/geomagpy/geomagpy', style={'color': '#38bdf8'}),
                ]),
            ],
        ),
    ],
)


@callback(
    Output('marcos-brokers-grid', 'children'),
    Output('core-services-strip', 'children'),
    Output('cron-table', 'data'),
    Output('live-update-config', 'children'),
    Output('db-gauge', 'value'),
    Output('db-gauge', 'max'),
    Output('db-gauge', 'color'),
    Output('base-gauge', 'value'),
    Output('base-gauge', 'max'),
    Output('base-gauge', 'color'),
    Output('archive-gauge', 'value'),
    Output('archive-gauge', 'max'),
    Output('archive-gauge', 'color'),
    Input('gauge-update', 'n_intervals'),
    Input('table-sort-mode', 'value'),
)
def update_status_and_cron(n, sort_mode):
    global statusdict, marcoslist
    crontable_now, _, marcoslist_now, statusdict = get_cron_jobs(
        statusdict=statusdict, cred=dbcred, archivepath=archivepath, logpath=logpath, debug=False
    )
    marcoslist = marcoslist_now

    ordered_brokers = list(marcoslist)
    if sort_mode == 'active_first':
        ordered_brokers.sort(key=lambda b: (0 if statusdict.get(b, {}).get('active') else 1, b))
    elif sort_mode == 'inactive_first':
        ordered_brokers.sort(key=lambda b: (0 if not statusdict.get(b, {}).get('active') else 1, b))

    broker_cards = [_broker_card_html(statusdict, name) for name in ordered_brokers] or [
        html.Div('No MARCOS brokers found.', style={'color': '#8b949e', 'fontSize': '0.82rem'})
    ]

    core_cards = [
        _service_rows_html('db', 'Database', statusdict.get('database', {})),
        _service_rows_html('monitor', 'Monitor', statusdict.get('monitor', {})),
        _service_rows_html('archive', 'Archive', statusdict.get('archive', {})),
    ]

    config_children = [
        html.Div(f'MARCOS jobs: {len(marcoslist)}'),
        html.Div(f'DB cred: {dbcred}'),
        html.Div(f'Refresh: {srate}s'),
    ]

    db_info = statusdict.get('database', {})
    mon_info = statusdict.get('monitor', {})
    arc_info = statusdict.get('archive', {})

    return (
        broker_cards,
        core_cards,
        _prepare_cron_rows(crontable_now, sort_mode),
        config_children,
        db_info.get('used'), db_info.get('space'), _gauge_color(db_info.get('space')),
        mon_info.get('used'), mon_info.get('space'), _gauge_color(mon_info.get('space')),
        arc_info.get('used'), arc_info.get('space'), _gauge_color(arc_info.get('space')),
    )


@callback(
    Output('key-dropdown', 'options'),
    Output('key-dropdown', 'value'),
    Input('data-dropdown', 'value'),
)
def update_keydrop(datavalue):
    result_now = get_datainfo_from_db(cred=dbcred)
    return get_graph_keys(datavalue, result_now)


@callback(
    Output('sensors-table', 'data'),
    Output('sensors-table', 'columns'),
    Input('sensor-dropdown', 'value'),
    Input('table-sort-mode', 'value'),
)
def update_sensors_table(datavalue, sort_mode):
    result_now = get_datainfo_from_db(cred=dbcred)
    if datavalue and datavalue.startswith("Sensor"):
        rows, cols = convert_datainfo_to_datatable(result_now)
    else:
        rows, cols = convert_datainfo_to_idtable(result_now)
    return _prepare_sensor_rows(rows, sort_mode), [{'id': c, 'name': c} for c in cols]


@callback(
    Output('live-graph', 'figure'),
    Input('graph-update', 'n_intervals'),
    Input('heightslider', 'value'),
    Input('durationslider', 'value'),
    Input('data-dropdown', 'value'),
    Input('key-dropdown', 'value'),
    prevent_initial_call=True,
)
def update_graph(n, hvalue, duration, datavalue, keyvalue):
    if not datavalue or not keyvalue:
        return go.Figure()

    result_now = get_datainfo_from_db(cred=dbcred)
    data, names = get_data(datavalue, [keyvalue], datainfo=result_now, duration=duration, cred=dbcred)

    fig = make_subplots(rows=len(names), cols=1, vertical_spacing=0.1)
    fig.update_layout(
        template='plotly_dark',
        paper_bgcolor='#11141c',
        plot_bgcolor='#11141c',
        height=int(hvalue),
        margin={'l': 42, 'r': 14, 'b': 24, 't': 12},
        legend={'x': 0, 'y': 1, 'xanchor': 'left'},
    )
    fig.update_xaxes(showline=True, linecolor='#2d333b', gridcolor='rgba(255,255,255,0.07)')
    fig.update_yaxes(showline=True, linecolor='#2d333b', gridcolor='rgba(255,255,255,0.07)')

    for idx, name in enumerate(names, start=1):
        fig.add_trace(
            {
                'x': data['time'],
                'y': data[name],
                'name': name,
                'mode': 'lines+markers',
                'type': 'scatter',
                'line': {'color': '#38bdf8', 'width': 2},
                'marker': {'size': 4},
            },
            idx,
            1,
        )

    return fig