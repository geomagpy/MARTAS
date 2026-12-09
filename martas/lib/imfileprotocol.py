# ###################################################################
# Import packages
# ###################################################################

import struct  # for binary representation
import socket  # for hostname identification
import string  # for ascii selection
import numpy as np
from datetime import datetime, timedelta, timezone
from twisted.python import log

from martas.core import methods as mm
from martas.lib import publishing
from magpy.stream import read, DataStream, join_streams
import glob
import os


## File protocol
## --------------------

class IMfileProtocol(object):
    """
    DESCRIPTION
       Protocol to read INTERMAGNET (actually MagPy) file data
       and broadcast/publish it in a MQTT stream.
       The selected data source (directory) is scanned for most
       recent data files matching a defined format.
       IMFile requires a path and a sensorid (if not contained in the file)
       IMFile is an active protocol, requesting data at defined periods.
       DataID name generation is using sensorid (from file header if present,
       otherwise from sensors.cfg) and revision number (if provided).
    EXAMPLE
       sensors.cfg:
       WICadjusted,/home/leon/Cloud/Daten,-,-,-,-,active,None,30,1,IMfile,*.min,-,0001,-,-,-,magnetism,-
    """

    def __init__(self, client, sensordict, confdict):
        self.client = client
        self.sensordict = sensordict
        self.confdict = confdict
        self.count = 0  # counter for sending header information
        self.sensor = sensordict.get('sensorid')
        self.hostname = socket.gethostname()
        self.printable = set(string.printable)
        self.datalst = []
        self.datacnt = 0
        self.metacnt = 10
        self.revision = self.sensordict.get('revision', '')
        if self.revision in ['-', 'None', None]:
            self.revision = ''
        self.payloadformat = confdict.get("payloadformat", "martas")
        try:
            self.requestrate = int(self.sensordict.get('rate', '-'))
        except Exception:
            self.requestrate = 30

        if self.requestrate < 30:
            log.msg('  -> Requestrate below 30 not accepted for IMFile. Setting 30sec')
            self.requestrate = 30

        self.deltathreshold = confdict.get('timedelta')

        # debug mode
        debugtest = confdict.get('debug')
        self.debug = False
        if debugtest == 'True':
            log.msg('     DEBUG - {}: Debug mode activated.'.format(self.sensordict.get('protocol')))
            self.debug = True
        else:
            log.msg('  -> Debug mode = {}'.format(debugtest))

        # QOS
        self.qos = int(confdict.get('mqttqos', 0))
        if self.qos not in [0, 1, 2]:
            self.qos = 0
        log.msg("  -> setting QOS:", self.qos)

        # IMFile specific
        self.lastt = None
        self.filewildcard = sensordict.get('name')
        self.pathname = sensordict.get('port')
        if not self.filewildcard:
            self.filewildcard = '*'
        log.msg("  -> checking for files:", self.pathname, self.filewildcard)
        filepath = self.get_latest_file(self.pathname, self.filewildcard)

        if filepath:
            log.msg("  -> SUCCESS: most recent file in given path-filename structure is {}".format(filepath))
            self.connectionMade(self.sensor)
        else:
            self.connectionLost(self.sensor, "Files corresponding to filestructure not found - check path")
            return

    def connectionMade(self, imfile):
        log.msg('  -> Filestructure {} connected.'.format(imfile))

    def connectionLost(self, imfile, reason=''):
        log.msg('  -> Filestructure access {} lost/not connected. ({})'.format(imfile, reason))

    def get_latest_file(self, path, source):
        fullpath = os.path.join(path, source)
        if self.debug:
            log.msg("  -> DEBUG - checking for files: {}".format(fullpath))
        filelist = glob.glob(fullpath, recursive=True)
        filelist.sort(key=os.path.getctime)
        return filelist[-2:]

    def resolve_sensorid(self, data):
        """
        Uses SensorID from the loaded DataStream header if available;
        falls back to sensors.cfg sensorid + revision.
        """
        file_sensorid = data.header.get('SensorID', '')
        if file_sensorid and str(file_sensorid).strip() not in ['', '-', 'None']:
            sensorid = str(file_sensorid).strip()
            if self.revision and not sensorid.endswith("_" + self.revision):
                sensorid = "{}_{}".format(sensorid, self.revision)
            return sensorid

        if self.revision:
            return "{}_{}".format(self.sensor, self.revision)
        return self.sensor

    def get_headline_info(self, data):
        """
        Extracts keys, column names (contents), and units from DataStream.header
        (falling back to sensordict definitions or MagPy key names if absent).
        """
        keys = data._get_key_headers()
        units, elements = [], []

        cfg_elems = [e.strip() for e in str(self.sensordict.get('elements', '')).split(',') if e.strip() and e.strip() != '-']
        cfg_units = [u.strip() for u in str(self.sensordict.get('units', '')).split(',') if u.strip() and u.strip() != '-']

        for idx, key in enumerate(keys):
            ele = str(data.header.get("col-{}".format(key), "")).strip()
            if not ele or ele == '-':
                ele = cfg_elems[idx] if idx < len(cfg_elems) else key

            un = str(data.header.get("unit-col-{}".format(key), "")).strip()
            if not un or un == '-':
                un = cfg_units[idx] if idx < len(cfg_units) else "None"

            # Avoid spaces/brackets breaking the space-delimited MagPyBin header line
            ele_clean = ele.replace(' ', '_').replace('[', '(').replace(']', ')')
            un_clean = un.replace(' ', '_').replace('[', '(').replace(']', ')')

            elements.append(ele_clean)
            units.append(un_clean)

        return keys, units, elements

    def sendRequest(self):
        """
        Periodic method to read new records from the latest files and stream via MQTT / buffer.
        """
        t1 = datetime.now(timezone.utc).replace(tzinfo=None)
        outdate = datetime.strftime(t1, "%Y-%m-%d")
        bufferfilename = outdate
        data = DataStream()

        if self.debug:
            log.msg("  -> DEBUG - Sending periodic request ...")

        filepaths = self.get_latest_file(self.pathname, self.filewildcard)
        if not filepaths:
            if self.debug:
                log.msg("  -> DEBUG - no matching files found in {}".format(self.pathname))
            return

        if self.debug:
            log.msg("  -> DEBUG - reading {}".format(filepaths))
        try:
            for filepath in filepaths:
                tmp = read(filepath)
                data = join_streams(data, tmp)
            if len(data) > 0:
                data = data.sorting()
            if self.debug:
                log.msg("  -> DEBUG - read {}, with {} rows".format(filepaths, len(data)))
        except Exception as e:
            log.msg("  -> ERROR - accessing files at {}: {}".format(filepaths, e))
            return

        if not len(data) > 0:
            if self.debug:
                log.msg("  -> DEBUG - obtained empty file structure")
            return

        # Determine SensorID (prefer file header SensorID over sensors.cfg)
        sensorid = self.resolve_sensorid(data)
        if self.debug:
            log.msg("  -> DEBUG - dealing with sensor {}".format(sensorid))

        # Trim data set and only work with most recent data
        ts, te = data.timerange()
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        if not self.lastt:
            # On initial run, only process recent window (2x requestrate) instead of entire file history
            tlow = max(ts, te - timedelta(seconds=self.requestrate * 2))
            self.lastt = tlow
        else:
            tlow = self.lastt

        if te <= tlow:
            if self.debug:
                log.msg("  -> DEBUG - no new data at {} - file covers until {}".format(now, te))
            return

        if self.debug:
            log.msg("  -> DEBUG - trimming data from {}".format(tlow))
        data = data.trim(starttime=tlow + timedelta(microseconds=1))
        if not len(data) > 0:
            return
        self.lastt = te

        # Obtain header information (keys, column contents, units)
        keystab, units, elems = self.get_headline_info(data)
        if self.debug:
            log.msg("  -> DEBUG - creating head line with {}, {}, {}, {}".format(sensorid, keystab, units, elems))

        multplier = '[' + ','.join(map(str, [10000] * len(keystab))) + ']'
        packcode = '6HL' + ''.join(['q'] * len(keystab))
        header = (
            "# MagPyBin {} {} {} {} {} {} {}".format(
                sensorid,
                '[' + ','.join(keystab) + ']',
                '[' + ','.join(elems) + ']',
                '[' + ','.join(units) + ']',
                multplier,
                packcode,
                struct.calcsize('<' + packcode)
            )
        )

        # Merge file header metadata (SensorID, col-*, unit-col-*, etc.) with sensordict
        merged_meta = dict(self.sensordict)
        merged_meta.update(data.header)
        merged_meta['sensorid'] = sensorid
        merged_meta['SensorID'] = sensorid
        merged_meta['elements'] = ','.join(elems)
        merged_meta['units'] = ','.join(units)

        # Transpose data columns for row-wise packing
        dataarray = data.ndarray
        orglist = [col for col in dataarray if len(col) == len(dataarray[0])]
        newli = np.transpose(orglist)

        for dataline in newli:
            timestamp = dataline[0].strftime("%Y-%m-%d %H:%M:%S.%f")
            data_bin = None
            datearray = []
            try:
                datearray = mm.time_to_array(timestamp)
                for i, para in enumerate(keystab):
                    try:
                        val = int(float(dataline[i + 1]) * 10000)
                    except Exception:
                        val = 999990000
                    datearray.append(val)
                data_bin = struct.pack('<' + packcode, *datearray)  # little endian
            except Exception:
                log.msg('Error while packing binary data')

            if self.confdict.get('bufferdirectory', '') != '' and data_bin:
                mm.data_to_file(self.confdict.get('bufferdirectory'), sensorid, bufferfilename, data_bin, header)
            if self.debug:
                log.msg("  -> DEBUG - sending ... {} | {}".format(','.join(list(map(str, datearray))), header))
            self.sendData(
                sensorid,
                ','.join(list(map(str, datearray))),
                header,
                stack=len(newli) - 1,
                fullhead=merged_meta
            )

        if self.debug:
            t2 = datetime.now(timezone.utc).replace(tzinfo=None)
            log.msg("  -> DEBUG - Needed {}".format(t2 - t1))

    def sendData(self, sensorid, data, head, stack=None, fullhead=None):
        if not fullhead:
            fullhead = {}

        topic = self.confdict.get('station') + '/' + sensorid
        senddata = False
        if stack is None:
            stack = int(self.sensordict.get('stack', 1))
        coll = stack

        if coll > 1:
            self.metacnt = 1  # send meta data with every block
            if self.datacnt < coll:
                self.datalst.append(data)
                self.datacnt += 1
            else:
                senddata = True
                data = ';'.join(self.datalst)
                self.datalst = []
                self.datacnt = 0
        else:
            senddata = True

        if senddata:
            if self.payloadformat in ["intermagnet", "immqtt", "bgsmqtt"]:
                if self.debug:
                    print("Publishing INTERMAGNET", topic, data, head)
                pubdict = publishing.intermagnet(
                    None, topic=topic, data=data, head=head,
                    imo=self.confdict.get('station', ''), meta=fullhead
                )
                if self.debug:
                    print("Pubdict ", pubdict)
            else:
                pubdict, count = publishing.martas(
                    None, topic=topic, data=data, head=head, count=self.count,
                    changecount=self.metacnt,
                    imo=self.confdict.get('station', ''), meta=fullhead
                )
                self.count = count
            for pub_topic in pubdict:
                if self.debug:
                    print("Publishing", pub_topic, pubdict.get(pub_topic))
                self.client.publish(pub_topic, pubdict.get(pub_topic), qos=self.qos)