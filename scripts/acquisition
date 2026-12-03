#!/usr/bin/env python
"""
Secondary acquisition routine of MARTAS:
MQTT protocol by Roman Leonhardt and Rachel Bailey to be used in the Conrad Observatory.

How should it work:
PURPOSE:
acquisition_mqtt.py reads e.g. serial data and publishes that using the mqtt protocol.
An "collector" e.g. MARCOS can subscribe to the "publisher" and access the data stream.

REQUIREMENTS:
1.) install a MQTT broker (e.g. ubuntu (< 16.04):
sudo apt-add-repository ppa:mosquitto-dev/mosquitto-ppa
sudo apt-get update
sudo apt-get install mosquitto mosquitto-clients)
2.) Secure comm and authencation: https://www.digitalocean.com/community/tutorials/how-to-install-and-secure-the-mosquitto-mqtt-messaging-broker-on-ubuntu-16-04

METHODS:
acquisition_mqtt.py contains the following methods:

GetSensors: read a local definition file (sensors.txt) which contains information
            on SensorID, Port, Bausrate (better Serial communication details), active/passive,
            init requirements, optional SensorDesc

GetDefaults: read initialization file with local paths, publishing server, ports, etc.

SendInit: send eventually necessary initialization data as defined in sensors.txt

GetActive: Continuously obtain serial data from instrument and convert it to an binary
           information line to be published (using libraries)

GetPassive: Send scheduled request to serial port to obtain serial data from instrument
            and convert it to an binary information line to be published (using libraries)

1. how to convert incoming serial datalines to magpy.stream contents
2. an eventual initialization protocol too be send to the serial port before
3.
call method: defined here

Usage:
sudo python acquisition.py

"""

# ###################################################################
# Import packages
# ###################################################################
## Import MagPy
## -----------------------------------------------------------
#local = True
#if local:
#    import sys
#    sys.path.insert(1,'/home/leon/Software/magpy-git/')

import threading
import sys, getopt, os
from datetime import datetime, timezone
import time
import socket
import subprocess
import importlib

## Import MagPy packages
## -----------------------------------------------------------
from magpy.opt import cred as mpcred

## Import specific MARTAS packages
## -----------------------------------------------------------
sys.path.insert(1,'/home/leon/Software/MARTAS/')
from martas.core import methods as mm
from martas.version import __version__

## Import MQTT
## -----------------------------------------------------------
import paho.mqtt.client as mqtt
import paho.mqtt
import ssl

## Import twisted for serial port communication and web server
## -----------------------------------------------------------
if sys.platform == 'win32':
    ## on windows, we need to use the following reactor for serial support
    ## http://twistedmatrix.com/trac/ticket/3802
    ##
    from twisted.internet import win32eventreactor
    win32eventreactor.install()
# IMPORT TWISTED

from twisted.internet import reactor
from twisted.python import log
from twisted.internet.serialport import SerialPort


# ###################################################################
# Default specifications and initialization parameters
# ###################################################################

now = datetime.now(timezone.utc).replace(tzinfo=None)
hostname = socket.gethostname()
msgcount = 0


SUPPORTED_PROTOCOLS = {'Env' : {"name" : "Envrionement 05 sensor", "type" : "passive", "status" : "productive"},
                       'Ow' : {"name" : "One wire sensors", "status" : "productive"},
                       'Lemi' : {"name" : "LEMI sensors L25 and L36", "status" : "productive"},
                       'Arduino' : {"name" : "Arduino microcontroller", "status" : ""},
                       'GSM90' : {"name" : "GEM Systems Overhauser observatory 90", "type" : "passive (init)", "status" : "productive"},
                       'GSM19' : {"name" : "GEM Systems Overhauser mobile 19", "status" : "productive"},
                       'Cs' : {"name" : "G823 Geometrics Cesium ", "status" : "productive"},
                       'POS1' : {"name" : "Quantum POS1 Overhauser", "type" : "passive (init)", "status" : "productive"},
                       'MySQL' : {"name" : "MariaDB/MySQL database", "status" : "productive"},
                       'Lm' : {"name" : "", "status" : ""},
                       'Lnm' : {"name" : "Thiess Laser Disdrometer", "status" : ""},
                       'BM35' : {"name" : "Pressure", "type" : "passive (init)", "status" : "productive"},
                       'Test' : {"name" : "Test environment"},
                       'GP20S3' : {"name" : "GEM Systems Potassium Gradiometer", "status" : "productive"},
                       'Active' : {"name" : ""},
                       'ActiveArduino' : {"name" : "One wire sensors"},
                       'DSP' : {"name" : "Wind speed"},
                       'Disdro' : {"name" : ""},
                       'ad7714' : {"name" : "24bit ADC AD7714"},
                       'fluke289' : {"name" : "Fluke 289 Multimeter"},
                       'cr1000jc' : {"name" : ""},
                       'GIC' : {"name" : "GIC Webservice Austria TU Graz"},
                       'obsdaq' : {"name" : "Mingeo Obsdaq 24bit"},
                       'IMfile' : {"name" : "MagPy readable data files"},
                       'FourPL' : {"name" : "Lippmann 4PL geoelectric sensor", "status" : "productive"},
                       'BME280I2C' : {"name" : "BME280 T/P/rh probe on I2C", "status" : "productive"},
                       'GNSSHAT' : {"name" : "Waveshare GSM/GPRS/GNSS Hat", "status" : "develop"},
                       'MMC5603I2C' : {"name" : "MMC5603 magnetic probe on I2C", "status" : "develop"},
                       }

#SUPPORTED_PROTOCOLS = ['Env','Ow','Lemi','Arduino','GSM90','GSM19','Cs','POS1','MySQL','Lm','Lnm','BM35','Test','GP20S3','Active','ActiveArduino','DSP','Disdro','ad7714','fluke289','cr1000jc','GIC','obsdaq','imfile','FourPL','BME280I2C'] # should be provided by MagPy

"""
Protocol types:
ok		Env   		: py2,py3	: passive		: environment
ok		Ow		: py2 		: active (group)	: environment
ok		Arduino		: py2,py3	: passive (group)	: environment
ok              ActiveArduino   : py2,py3	: active (group)        : all
ok		BM35		: py2		: passive 		: environment
ok      	Lemi		: py2,py3	: passive		: mag
ok      	GSM90		: py2,py3		: passive (init)	: mag
ok      	POS1		: py2,py3	: passive (init)	: mag
written (time test missing)GSM19: py2		: passive 		: mag
ok	 	Cs		: py2,py3	: passive 		: mag
ok	   	ObsDaq 	: py2,p3		: passive		: mag
ok		MySQL		: py2		: active (group)	: general db call
-	        Active		:		: active		: general active call
current work	CR1000		: py2		: active		: all
ok 		Test 	  	: py2		: active                : random number
ok		Lnm		: py2		: active 		: environment
ok		Disdro		: py2		: active 		: environment
ok              AD7714          : py2 		: autonomous		: general ADC
current work              IMFile          : py3 		: active		: read files
current work              FourPL          : py3 		: active		: 4point light geoelectric
current work              BME280I2C       : py3 		: active		: I2C pins on raspberry with BME280 T-humidity-pressure
current work              GNSSHAT       : py3 		: active		: I2C pins on raspberry with BME280 T-humidity-pressure
current work              MMC5603I2C       : py3 		: active		: I2C pins on raspberry with BME280 T-humidity-pressure
"""

try:
    # if sslpsk2 is available import the moduls and create necessary classes
    from sslpsk2.sslpsk2 import _ssl_set_psk_server_callback, _ssl_set_psk_client_callback

    def _ssl_setup_psk_callbacks(sslobj):
        psk = sslobj.context.psk
        hint = sslobj.context.hint
        identity = sslobj.context.identity
        if psk:
            if sslobj.server_side:
                cb = psk if callable(psk) else lambda _identity: psk
                _ssl_set_psk_server_callback(sslobj, cb, hint)
            else:
                cb = psk if callable(psk) else lambda _hint: psk if isinstance(psk, tuple) else (psk, identity)
                _ssl_set_psk_client_callback(sslobj, cb)


    class SSLPSKContext(ssl.SSLContext):
        @property
        def psk(self):
            return getattr(self, "_psk", None)

        @psk.setter
        def psk(self, psk):
            self._psk = psk

        @property
        def hint(self):
            return getattr(self, "_hint", None)

        @hint.setter
        def hint(self, hint):
            self._hint = hint

        @property
        def identity(self):
            return getattr(self, "_identity", None)

        @identity.setter
        def identity(self, identity):
            self._identity = identity


    class SSLPSKObject(ssl.SSLObject):
        def do_handshake(self, *args, **kwargs):
            if not hasattr(self, '_did_psk_setup'):
                _ssl_setup_psk_callbacks(self)
                self._did_psk_setup = True
            super().do_handshake(*args, **kwargs)


    class SSLPSKSocket(ssl.SSLSocket):
        def do_handshake(self, *args, **kwargs):
            if not hasattr(self, '_did_psk_setup'):
                _ssl_setup_psk_callbacks(self)
                self._did_psk_setup = True
            super().do_handshake(*args, **kwargs)


    SSLPSKContext.sslobject_class = SSLPSKObject
    SSLPSKContext.sslsocket_class = SSLPSKSocket

except:
    pass


def SendInit(confdict,sensordict):
    """
    DESCRIPTION:
    send eventually necessary initialization data as defined in sensors.conf
    """
    pass

"""
def do_every (interval, worker_func, iterations = 0):
    if iterations != 1:
        threading.Timer(interval,do_every, [interval, worker_func, 0 if iterations == 0 else iterations-1]).start ()
    worker_func()
"""

def do_every(interval, worker_func, iterations=0):
    try:
        worker_func()
    except Exception as e:
        log.msg(f"Error in worker_func {worker_func}: {e}")
    if iterations != 1:
        t = threading.Timer(
            interval,
            do_every,
            [interval, worker_func, 0 if iterations == 0 else iterations - 1]
        )
        t.daemon = True
        t.start()


def active_thread(confdict,sensordict, mqttclient, activeconnections):
    """
    1. identify protocol from sensorid
    2. Apply protocol (read serial and return data)
    3. add data to Publish
    -> do all that in while True
    """
    prot = {}
    protocol = None
    sensorid = sensordict.get('sensorid')
    log.msg("Starting active thread for {}".format(sensorid))
    protocolname = sensordict.get('protocol')
    log.msg("  -> Importing protocol {}".format(protocolname))

    protlst = [activeconnections[key] for key in activeconnections]
    amount = protlst.count(protocolname) + 1 # LoadTEST_1234 existing connections (new amount is len(exist)+1)
    if protocolname in SUPPORTED_PROTOCOLS:
        module = "martas.lib.{}protocol".format(protocolname.lower())
        cls = "{}Protocol".format(protocolname)
        pname =  "{}{}".format(protocolname, amount)
        if confdict.get('debug') == 'True':
            log.msg("DEBUG -> Importing: {} from {}".format(cls,module))
        prot[pname] = getattr(importlib.import_module(module), cls)
        if confdict.get('debug') == 'True':
            print("... importing done")
            print("Initializing the protocol ...")
        protocol = prot.get(pname)(mqttclient, sensordict, confdict)
        log.msg("... protocol successfully initialized")
    else:
        log.msg("  -> did not find protocol in SUPPORTED_PROTOCOLS")

    log.msg("  -> Starting active thread ...")

    try:
        rate = float(sensordict.get('rate'))
        log.msg("  -> using provided sampling rate of {} sec".format(rate))
    except:
        log.msg("  -> did not find appropriate sampling rate - using 30 sec")
        rate = 30.

    do_every(rate, protocol.sendRequest)

    activeconnection = {sensorid: protocolname}
    log.msg("  -> active connection established ... sampling every {} sec".format(rate))

    return activeconnection

def passive_thread(confdict,sensordict, mqttclient, establishedconnections):
    """
    1. identify protocol from sensorid
    2. Apply protocol (read serial and return data)
    3. add data to Publish
    -> do all that in while True
    """
    prot = {}
    pname = None
    protocol = None
    sensorid = sensordict.get('sensorid')
    log.msg("Starting passive thread for {}".format(sensorid))
    protocolname = sensordict.get('protocol')
    log.msg("  -> Found protocol {}".format(protocolname))
    protlst = [establishedconnections[key] for key in establishedconnections]
    amount = protlst.count(protocolname) + 1 # Load existing connections (new amount is len(exist)+1)
    #amount = 1                           # Load existing connections (new amount is len(exist)+1)
    if protocolname in SUPPORTED_PROTOCOLS:
        module = "martas.lib.{}protocol".format(protocolname.lower())
        cls = "{}Protocol".format(protocolname)
        pname =  "{}{}".format(protocolname, amount)
        if confdict.get('debug') == 'True':
            log.msg("DEBUG -> Importing: {} from {}".format(cls, module))
        prot[pname] = getattr(importlib.import_module(module), cls)
        if confdict.get('debug') == 'True':
            print("... importing done")
            print("Initializing the protocol ...")
        protocol = prot.get(pname)(mqttclient, sensordict, confdict)
        log.msg("... protocol successfully initialized")
    else:
        log.msg("  -> did not find protocol in SUPPORTED_PROTOCOLS")

    port = confdict['serialport']+sensordict.get('port')
    log.msg("  -> Connecting to port {} ...".format(port))
    if confdict.get('debug') == 'True':
        log.msg("DEBUG -> perameters - protocol {}, port {}, baudrate {}".format(pname, port, int(sensordict.get('baudrate'))))
    serialPort = SerialPort(protocol, port, reactor, baudrate=int(sensordict.get('baudrate')))

    passiveconnection = {sensorid: protocolname}
    log.msg("  -> passive connection established")

    return passiveconnection

def auto_thread(confdict,sensordict, mqttclient, establishedconnections):
    """
    1. identify protocol from sensorid
    2. Apply protocol (an autonoumous thread will be started, who publishes data)
    """
    prot = {}
    sensorid = sensordict.get('sensorid')
    log.msg("Starting auto thread for {}".format(sensorid))
    protocolname = sensordict.get('protocol')
    log.msg("  -> Found protocol {}".format(protocolname))
    protlst = [establishedconnections[key] for key in establishedconnections]
    amount = protlst.count(protocolname) + 1 # Load existing connections (new amount is len(exist)+1)
    #amount = 1                           # Load existing connections (new amount is len(exist)+1)
    if protocolname in SUPPORTED_PROTOCOLS:
        module = "martas.lib.{}protocol".format(protocolname.lower())
        cls = "{}Protocol".format(protocolname)
        pname =  "{}{}".format(protocolname, amount)
        if confdict.get('debug') == 'True':
            log.msg("DEBUG -> Importing: {} from {}".format(cls, module))
        prot[pname] = getattr(importlib.import_module(module), cls)
        if confdict.get('debug') == 'True':
            print("... importing done")
            print("Initializing the protocol ...")
        protocol = prot.get(pname)(mqttclient, sensordict, confdict)
        log.msg("... protocol successfully initialized")
    else:
        log.msg("  -> did not find protocol in SUPPORTED_PROTOCOLS")

    autoconnection = {sensorid: protocolname}
    log.msg("  ->  autonomous connection established")

    return autoconnection

# -------------------------------------------------------------------
# MQTT connect:
# -------------------------------------------------------------------

# 1. Callbacks (kompatibel mit Paho v1 und v2)
def on_connect(client, userdata, flags, rc, properties=None):
    log.msg("Connected to MQTT broker with result code " + str(rc))
    global msgcount
    if rc == 0 and msgcount < 4:
        log.msg("Moving on...")
    elif rc == 5 and msgcount < 4:
        log.msg("Authentication required")
    msgcount += 1

def on_disconnect(client, userdata, *args):
    rc = args[1] if len(args) > 1 else (args[0] if args else "unknown")
    log.msg(f"Disconnected from MQTT broker (rc={rc}). Automatic reconnect active...")

"""
def on_connect(client, userdata, flags, rc, properties):
    log.msg("Connected with result code " + str(rc))
    global msgcount
    if rc == 0 and msgcount < 4:
        log.msg("Moving on...")
    elif rc == 5 and msgcount < 4:
        log.msg("Authentication required")
    msgcount += 1
    # add a counter here with max logs
"""

def on_message(client, userdata, message):
   # Decode the payload to get rid of the 'b' prefix and single quotes:
   log.msg('It is ' + str(message.payload.decode("utf-8")))

"""
def on_disconnect(client, userdata, message):
   log.msg("Disconnected from the broker.")
"""

#####################################################################
# MAIN PROGRAM
#####################################################################

def main(argv):
    ##
    ## Run like: python acquisition.py -m '/home/cobs/MARTAS/defaults.conf'

    global now
    global hostname
    global msgcount
    global SUPPORTED_PROTOCOLS

    passive_count = 0
    active_count = 0
    martasfile = 'martas.cfg'
    cred = ''
    creduser = ''
    credhost = ''
    pskidentity = b""
    pskpwd = ""
    pwd = 'None'
    debug = False
    test = False
    conf={}

    ##  Get eventually provided options
    ##  ----------------------------
    usagestring = 'acquisition.py -m <martas>'
    try:
        opts, args = getopt.getopt(argv,"hm:TD",["martas=","test=","debug=",])
    except getopt.GetoptError:
        print('Check your options:')
        print(usagestring)
        sys.exit(2)

    for opt, arg in opts:
        if opt == '-h':
            print('------------------------------------------------------')
            print('Usage:')
            print(usagestring)
            print('------------------------------------------------------')
            print('Options:')
            print('-h                             help')
            print('-m                             path to martas configuration')
            print('------------------------------------------------------')
            print('Examples:')
            print('1. Basic (using defauilt martas.cfg')
            print('   python acquisition.py')
            print('2. Using other configuration')
            print('   python acquisition.py -m "/home/myuser/mymartas.cfg"')
            sys.exit()
        elif opt in ("-m", "--martas"):
            martasfile = arg
        elif opt in ("-T", "--test"):
            test = True
        elif opt in ("-D", "--debug"):
            debug = True

    ##  Load defaults dict
    ##  ----------------------------
    conf = mm.get_conf(martasfile)
    conf["station"] = conf.get("station").lower()
    if conf.get('debug') in ["True","TRUE","true"]:
        debug = True

    if debug:
        print (" Running acquisition tool in debug mode")

    if test:
        # When running test then conf will be predefined
        conf["station"] = "TST".lower()
        conf["broker"] = "localhost"
        conf["bufferdirectory"] = "/tmp"
        conf["logging"] = "sys.stdout"
        conf["debug"] = "True"

    # Add a check routine here whether conf information was obtained
    if debug:
        print ("Configuration:", conf)

    cred = conf.get('mqttcred',"")
    credpath = conf.get('credentialpath', None)
    broker = conf.get('broker',"")
    mqttport = int(conf.get('mqttport',1883))
    mqttdelay = int(conf.get('mqttdelay',60))
    mqttcert = conf.get('mqttcert',"")
    mqttpsk = conf.get('mqttpsk',"")
    if mqttpsk:
        pskidentity = mpcred.lc(mqttpsk, 'user', path=credpath)
        pskpwd = mpcred.lc(mqttpsk, 'passwd', path=credpath)
    if debug:
        print ("MQTTPSK", mqttpsk, credpath)
        print ("PSKID", pskidentity)

    ##  Get Sensor data
    ##  ----------------------------
    sensorlist = mm.get_sensors(conf.get('sensorsconf',""))
    if test:
        sensorlist = [{'sensorid': 'TEST_1234_0001', 'port': 'USB0', 'baudrate': '57600', 'bytesize': '8', 'stopbits': '1', 'parity': 'N', 'mode': 'active', 'init': '', 'rate': '2', 'stack': '1', 'protocol': 'Test', 'name': 'TEST', 'serialnumber': '1234', 'revision': '0001', 'path': '-', 'pierid': 'MyPier', 'ptime': 'NTP', 'sensorgroup': 'Test environment'}]

    if debug:
        print ("Sensor data:", sensorlist)

    ## Check for credentials
    ## ----------------------------
    if not cred == '':
        try:
            print ("Accessing credential information for {}".format(cred))
            creduser = mpcred.lc(cred,'user',path=credpath)
            pwd = mpcred.lc(cred,'passwd',path=credpath)
        except:
            print ("error when accessing credentials")
            cred = ""
            pass

    ## create MQTT client
    ##  ----------------------------
    pahovers = paho.mqtt.__version__
    pahomajor = int(pahovers[0])
    client = None
    if debug:
        print (" MQTT version ", pahovers)
    if pahomajor <= 1:
        client = mqtt.Client(clean_session=True)
    else:
        mqttversion = int(conf.get("mqttversion", 2))
        if mqttversion == 2:
            print (" Importing MQTT API version 2")
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, clean_session=True)
        else:
            print (" Importing MQTT API version 1")
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, clean_session=True)

    if cred:
        # Should have two possibilities:
        print ("MQTT: password authentication")
        client.username_pw_set(username=creduser,password=pwd)

    if int(mqttport) >= 8883:
        if mqttcert:
            if debug:
                print("MQTT: TLS encryption based on certificate")
                print(mqttcert)
            client.tls_set(ca_certs=mqttcert)
        elif mqttpsk and pskidentity:
            if debug:
                print("MQTT: TLS encryption based on PSK - requires the sslpsk2 python module")
            # making use of discussions in https://github.com/eclipse-paho/paho.mqtt.python/issues/451
            #context = SSLPSKContext(ssl.PROTOCOL_TLS_CLIENT) # This does bot work for beaglebone (python3.11 clients)
            if debug:
                print ("MARTAS TLS: Deprecation warning - but necessary for old clients")
            context = SSLPSKContext(ssl.PROTOCOL_TLSv1_2)
            context.set_ciphers('PSK')
            context.psk = bytes.fromhex(pskpwd)
            context.identity = pskidentity.encode()
            client.tls_set_context(context)  # Here we apply the new `SSLPSKContext`
        else:
            if debug:
                print("MQTT: basic TLS")
            client.tls_set(ca_certs=None, certfile=None, keyfile=None, cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS,
                    ciphers=None)

    ##  Start Twisted logging system
    ##  ----------------------------
    if conf.get('logging').strip() == 'sys.stdout':
        log.startLogging(sys.stdout)
    else:
        try:
            print (" -- Logging to {}".format(conf.get('logging')))
            log.startLogging(open(conf.get('logging'),'a'))
            log.msg("----------------")
            log.msg("  -> Logging to {}".format(conf.get('logging')))
        except:
            log.startLogging(sys.stdout)
            print ("Could not open {}. Switching log to stdout.".format(conf['logging']))

    log.msg("----------------")
    log.msg("Starting MARTAS acquisition version {}".format(__version__))
    log.msg("----------------")

    ## connect to MQTT client
    ## ----------------------------
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    client.max_queued_messages_set(10000)

    try:
        client.connect_async(broker, mqttport, mqttdelay)
        client.loop_start()
        log.msg("MQTT background loop started (async connect to {}:{})".format(broker, mqttport))
    except Exception as e:
        log.msg("Critical error starting MQTT loop: {}".format(e))

    """
    client.on_connect = on_connect
    try:
        client.connect(broker, mqttport, mqttdelay)
        client.loop_start()
    except:
        log.msg("Critical error - no network connection available during startup or mosquitto server not running - check whether data is recorded")
    """

    establishedconnections = {}
    ## Connect to serial port (sensor dependency) -> returns publish
    # Start subprocesses for each publishing protocol
    for sensor in sensorlist:
        log.msg("----------------")
        log.msg("Sensor and Mode:", sensor.get('sensorid'), sensor.get('mode'))
        log.msg("----------------")
        init = sensor.get('init')
        if not init in ['','None',None,0,'-']:
            log.msg("  - Initialization using {}".format(init))
            initdir = conf.get('initdir')
            initapp = os.path.join(initdir,init)
            # Check if provided initscript is existing
            try:
                log.msg("  - running initialization {}".format(initapp))
                # initcall = "{} {}".format(sys.executable, initapp)  # only for python scripts
                # log.msg(subprocess.check_output(['/bin/sh',initapp])) # only for shell scripts
                # first line of init script has to be #!/bin/sh or #!/bin/sh , #/usr/bin/python etc...
                log.msg(subprocess.check_output(initapp))
            except subprocess.CalledProcessError as e:
                log.msg("  - init command '{}' returned with error (code {}): {}".format(e.cmd, e.returncode, e.output))
            except:
                pass
        if sensor.get('mode') in ['p','passive','Passive','P']:
            if debug:
                # In case of debug mode do not catch exceptions with try ... except
                connected = passive_thread(conf, sensor, client, establishedconnections)
                log.msg(" - Passive thread initiated in debug mode for {}. Ready to receive data ...".format(sensor.get('sensorid')))
                establishedconnections.update(connected)
                passive_count += 1
            else:
                try:
                    connected = passive_thread(conf,sensor,client,establishedconnections)
                    log.msg(" - Passive thread initiated for {}. Ready to receive data ...".format(sensor.get('sensorid')))
                    establishedconnections.update(connected)
                    passive_count +=1
                except:
                    log.msg(" - !!! Passive thread failed for {} !!!".format(sensor.get('sensorid')))
                    pass
        elif sensor.get('mode') in ['a','active','Active','A']:
            if debug:
                # In case of debug mode do not catch exceptions with try ... except
                connected_act = active_thread(conf, sensor, client, establishedconnections)
                log.msg(" - Active thread initiated in debug mode for {}. Periodically requesting data ...".format(
                    sensor.get('sensorid')))
            else:
                try:
                    log.msg(" - Active thread initiated for {}. Periodically requesting data ...".format(sensor.get('sensorid')))
                    connected_act = active_thread(conf,sensor,client,establishedconnections)
                except:
                    log.msg(" - !!! Active thread failed for {} !!!".format(sensor.get('sensorid')))
                    pass
        elif sensor.get('mode') in ['autonomous']:
            try:
                log.msg(" - Auto thread initiated for {}. Ready to receive data ...".format(sensor.get('sensorid')))
                connected_act = auto_thread(conf,sensor,client,establishedconnections)
            except Exception as e:
                log.msg(" - !!! Auto thread failed for {} !!!".format(sensor.get('sensorid')))
                log.msg(e)
                pass
        else:
            log.msg("acquisition: Mode not recognized")

        sensorid = sensor.get('sensorid')

    # Start all passive clients
    if passive_count > 0:
        log.msg("acquisition: Starting reactor for passive sensors. Sending data now ...")
        reactor.run()

    # TODO other solution - when the main thread stops, the deamons are killed!
    got_here = True
    print("main thread running ...")
    if got_here:
        while True:
            time.sleep(100)


if __name__ == "__main__":
   main(sys.argv[1:])
