##!/usr/bin/env python
"""
Get files from a remote server (to be reached by nfs, samba, ftp, sftp, scp, rsync, html or local directory)

file content is directly added to a data bank (or local file if preferred).
"""

import os
import sys
import stat
from magpy.stream import *
from magpy.core import database
from magpy.core.methods import testtime
from magpy.opt import cred as mpcred

from martas.core.methods import martaslog as ml
from martas.core import methods as mm

import re
import getopt
import fnmatch
import pexpect
import ftplib
import paramiko
import pwd
import zipfile
import tempfile
from dateutil import parser
from datetime import datetime, timezone, timedelta
from shutil import copyfile
import filecmp
import subprocess
import socket
import traceback
import shlex

"""
DESCRIPTION
    Downloads data by default in to an archive "raw" structure
    like /srv/archive/STATIONID/SENSORID/raw
    Adds data into a MagPy database (if writedatabase is True)
    Adds data into a basic archive structure (if writearchive is True)
    The application requires credentials of remote source and local database created by addcred

APPLICATION

   1) Getting binary data from a FTP Source every, scheduled day
    python3 file_download.py -c ../conf/collect-ftpsource.cfg
    in config "collect-ftpsource.cfg":
             sourcedatapath        :      /remote/data
             filenamestructure     :      *%s.bin

   2) Getting binary data from a FTP Source every, scheduled day, using seconday time column and an offset of 2.3 seconds
    python3 file_download -c ../conf/collect-ftpsource.cfg
    in config "collect-ftpsource.cfg":
             sourcedatapath        :      /remote/data
             filenamestructure     :      *%s.bin
             LEMI025_28_0002       :      defaulttimecolumn:sectime;time:-2.3

   3) Just download raw data to archive
    python3 file_download -c ../conf/collect-ftpsource.cfg
    in config "collect-ftpsource.cfg":
             writedatabase     :      False
             writearchive      :      False

   4) Rsync from a ssh server (passwordless access to remote machine is necessary, cred file does not need to contain a pwd)
    python3 file_download.py -c ../conf/collect-ftpsource.cfg
    in config "collect-ftpsource.cfg":
             protocol          :      rsync
             writedatabase     :      False
             writearchive      :      False

   5) SFTP from a restricted SFTP server (supports custom port, password or SSH key, walksubdirs and deleteremote)
    python3 file_download.py -c ../conf/collect-sftpsource.cfg
    in config "collect-sftpsource.cfg":
             protocol          :      sftp
             sourcedatapath    :      /remote/data
             walksubdirs       :      True
             dateformat        :      %Y-%m-%d
             filenamestructure :      *%s*
             subdirectory      :      Y

   6) Uploading raw data from local raw archive
    python3 file_download.py -c ../conf/collect-localsource.cfg
    in config "collect-localsource.cfg":
             protocol          :
             sourcedatapath    :      /srv/archive/DATA/SENSOR/raw
             writedatabase     :      False
             writearchive      :      True
             forcerevision     :      0001

    python3 file_download.py -c ../conf/collect-source.cfg -d 10 -e 2020-10-20

    Debugging option:
    python3 file_download.py -c ../conf/collect-source.cfg -D
"""


def walk_dir(directory_path, filename, date, dateformat, debug=False):
    """
    Method to extract filename with wildcards or date patterns by walking through a local directory structure
    """
    pathlist = []
    tcheck = datetime.now()
    if filename == '':
        filename = '*'
    if dateformat in ['', 'ctime', 'mtime']:
        filepat = filename
    else:
        filepat = filename % date
    if debug:
        print("Checking directory {} for files with {}".format(directory_path, filepat))
    for root, _, filenames in os.walk(directory_path):
        for fname in filenames:
            if fnmatch.fnmatch(fname, filepat):
                file_path = os.path.join(root, fname)
                if dateformat in ['ctime', 'mtime']:
                    if dateformat == 'ctime':
                        tcheck = datetime.fromtimestamp(os.path.getctime(file_path))
                    if dateformat == 'mtime':
                        tcheck = datetime.fromtimestamp(os.path.getmtime(file_path))
                    if tcheck.date() == date.date():
                        pathlist.append(file_path)
                else:
                    pathlist.append(file_path)
    return pathlist


def dir_extract(lines, filename, date, dateformat):
    """
    Method to extract filename with wildcards or date patterns from a directory listing
    """
    pathlist = []
    if filename == '':
        filename = '*'
    if dateformat in ['', 'ctime', 'mtime']:
        filepat = filename
    else:
        filepat = filename % date
    for line in lines:
        tokens = line.split()
        if not tokens[0][0] == "d" and len(tokens) == 9:
            time_str = tokens[5] + " " + tokens[6] + " " + tokens[7]
            if dateformat in ['ctime', 'mtime']:
                time = parser.parse(time_str)
                if time.date() == date.date():
                    pathlist.append(tokens[8])
            else:
                if fnmatch.fnmatch(tokens[8], filepat):
                    file_path = tokens[8]
                    pathlist.append(file_path)
        elif not tokens[0][0] == "d":
            if tokens[2] == '<DIR>':
                continue
            file_path = tokens[3]
            if len(tokens) == 5:
                file_path = file_path + ' ' + tokens[4]
            if fnmatch.fnmatch(file_path, filepat):
                pathlist.append(file_path)
    return pathlist


def die(child, errstr):
    print(errstr)
    print(child.before, child.after)
    child.terminate()
    exit(1)


def ssh_getlist(source, filename, date, dateformat, maxdate, cred=None, pwd_required=True, timeout=60, debug=False):
    """
    Method to extract filename with wildcards or date patterns via SSH find
    """
    if not cred:
        cred = {}
    pathlist = []
    print(filename, date)
    if dateformat in ['', 'ctime', 'mtime']:
        filepat = filename
    else:
        filepat = filename % date

    if debug:
        print("Running ssh_getlist for {}".format(filepat))

    def _obtain_search_criteria(fn):
        optstr = ""
        grepstr = ""
        if fn.find("[") >= 0:
            brack = fn[fn.find("[") + 1:fn.find("]")]
            opt = brack.split(',')
            for o in opt:
                if o == opt[-1]:
                    optstr += ' -name "*{}*"'.format(o)
                else:
                    optstr += ' -name "*{}*" -o'.format(o)
            fn = fn.replace(brack, '').replace('[]', '*')
        el = fn.split('*')
        el = [e for e in el if len(e) > 0]
        for e in el:
            grepstr += ' | grep "{}"'.format(e)
        return optstr, grepstr

    opt, grep = _obtain_search_criteria(filepat)
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    if not dateformat in ['', 'ctime', 'mtime']:
        searchstr = 'find {} -type f{}{}'.format(source, opt, grep)
    elif dateformat in ['ctime', 'mtime']:
        mindate = (now - date).days
        maxdate = (now - maxdate).days
        if maxdate == 0:
            searchstr = 'find {} -type f -{} -{}{}{}'.format(source, dateformat, mindate, opt, grep)
        else:
            searchstr = 'find {} -type f -{} -{} -{} +{}{}{}'.format(
                source, dateformat, mindate, dateformat, (mindate - maxdate), opt, grep
            )
    else:
        searchstr = 'find {} -type f{}{}'.format(source, opt, grep)

    if debug:
        print("Searchstring to identify files to copy: {}".format(searchstr))

    COMMAND = "ssh {}@{} -o LogLevel=ERROR -p {} '{}';".format(
        cred.get("user", ''), cred.get("address", ''), cred.get("port", 22), searchstr
    )
    if debug:
        print("Sending command: {}".format(COMMAND))
    child = pexpect.spawn(COMMAND)
    result = ""
    if timeout:
        child.timeout = timeout
    if pwd_required:
        i = child.expect([pexpect.TIMEOUT, 'assword: '])
        child.sendline(cred.get("password", ""))
    i = child.expect([pexpect.TIMEOUT, 'Permission denied', pexpect.EOF])
    if i == 0:
        die(child, 'ERROR!\nSSH timed out. Here is what SSH said:')
    elif i == 1:
        die(child, 'ERROR!\nIncorrect password Here is what SSH said:')
    elif i == 2:
        result = child.before
    if sys.version_info.major == 3:
        result = result.decode('ascii', errors='ignore')
    pathlist = result.split('\r\n')
    pathlist = [elem for elem in pathlist if not elem == '' and not elem == ' ']
    return pathlist


def _open_sftp(address, port=22, user='', password=''):
    """
    Opens an SSH/SFTP client connection via Paramiko (supports password and SSH keys).
    """
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kwargs = {
        'hostname': address,
        'port': int(port) if port else 22,
        'username': user,
        'timeout': 60,
    }
    if password:
        connect_kwargs['password'] = password
    ssh.connect(**connect_kwargs)
    return ssh, ssh.open_sftp()


def _match_sftp_pattern(fname, pattern):
    """
    Prüft den Dateinamen exakt per Regex gegen das Muster (inkl. Klammer-Varianten wie [LFZ,LFY]).
    Unabhängig von fnmatch-Eigenheiten.
    """
    fname = os.path.basename(str(fname).strip())
    pattern = str(pattern).strip()

    if '[' in pattern and ']' in pattern:
        start = pattern.index('[')
        end = pattern.index(']', start)
        variants = pattern[start + 1:end].split(',')
        expanded = [pattern[:start] + v.strip() + pattern[end + 1:] for v in variants]
    else:
        expanded = [pattern]

    for pat in expanded:
        # Wildcards * und ? in exakten Regex übersetzen
        regex_str = '^' + re.escape(pat).replace(r'\*', '.*').replace(r'\?', '.') + '$'
        if re.match(regex_str, fname):
            return True
    return False


def sftp_getlist(source, filename, datelist, dateformat, cred=None, walk=False, debug=False):
    """
    Searches a pure SFTP server for files (optionally walking subdirectories)
    matching timestamp patterns in filename or mtime/ctime.
    """
    if not cred:
        cred = {}
    if not filename:
        filename = '*'

    pathlist = []
    ssh = None
    sftp = None

    if dateformat in ['', 'ctime', 'mtime']:
        patterns = [filename]
    else:
        patterns = []
        for d in datelist:
            if d == 'dummy':
                continue
            pat = filename % d if '%s' in filename else filename
            if pat.strip('*') == '':
                continue
            patterns.append(pat)

    if debug:
        print(f"SFTP active search patterns ({len(patterns)}): {patterns}")

    if not patterns:
        print("  SFTP warning: No valid filename search patterns generated – skipping.")
        return []

    min_dt = min(datelist) if dateformat in ['ctime', 'mtime'] and datelist else None
    max_dt = max(datelist) if dateformat in ['ctime', 'mtime'] and datelist else None

    try:
        ssh, sftp = _open_sftp(
            address=cred.get('address', ''),
            port=cred.get('port', 22),
            user=cred.get('user', ''),
            password=cred.get('password', ''),
        )

        dirs_to_scan = [source.rstrip('/') or '/']
        while dirs_to_scan:
            current_dir = dirs_to_scan.pop(0)
            if debug:
                print(f"Checking SFTP directory: {current_dir}")
            try:
                entries = sftp.listdir_attr(current_dir)
            except IOError as e:
                print(f"  SFTP warning: cannot list {current_dir}: {e}")
                continue

            for entry in entries:
                remote_item = f"{current_dir}/{entry.filename}".replace('//', '/')
                if stat.S_ISDIR(entry.st_mode):
                    if walk:
                        dirs_to_scan.append(remote_item)
                else:
                    matched = False
                    for pat in patterns:
                        if _match_sftp_pattern(entry.filename, pat):
                            matched = True
                            break
                    if not matched:
                        continue

                    if dateformat in ['ctime', 'mtime']:
                        f_dt = datetime.fromtimestamp(entry.st_mtime, tz=timezone.utc).replace(tzinfo=None)
                        if min_dt and max_dt and (min_dt.date() <= f_dt.date() <= max_dt.date()):
                            pathlist.append(remote_item)
                    else:
                        if debug:
                            print(f"   -> MATCH: {entry.filename} against {patterns}")
                        pathlist.append(remote_item)
    finally:
        if sftp:
            sftp.close()
        if ssh:
            ssh.close()

    return sorted(set(pathlist))


def extract_date_from_filename(filepath, filename_pattern='', dateformat=''):
    """
    Extracts a datetime object from a filename using filenamestructure and dateformat.
    Falls back to standard regex date extraction if pattern matching fails.
    """
    basename = os.path.basename(filepath)

    # 1. Gezielte Extraktion anhand von filenamestructure (%s) und dateformat
    if filename_pattern and '%s' in filename_pattern and dateformat not in ['', 'ctime', 'mtime']:
        # Klammer-Varianten wie [LFZ,LFY] in Wildcard umwandeln
        clean_pat = re.sub(r'\[[^\]]+\]', '*', filename_pattern)
        # Regex aus filenamestructure bauen und %s als Capture-Gruppe erfassen
        parts = clean_pat.split('%s', 1)
        left_re = re.escape(parts[0]).replace(r'\*', '.*').replace(r'\?', '.')
        right_re = re.escape(parts[1]).replace(r'\*', '.*').replace(r'\?', '.')
        match = re.match(f'^{left_re}(.+?){right_re}$', basename)
        if match:
            date_candidate = match.group(1)
            try:
                if dateformat == '%b%d%y':
                    return datetime.strptime(date_candidate.title(), dateformat)
                return datetime.strptime(date_candidate, dateformat)
            except ValueError:
                pass

    # 2. Fallback: Gängige Datumsformate im Dateinamen suchen (YYYY-MM-DD, YYYYMMDD, YYYY_MM_DD)
    for regex, fmt in [
        (r'(\d{4}-\d{2}-\d{2})', '%Y-%m-%d'),
        (r'(\d{4}_\d{2}_\d{2})', '%Y_%m_%d'),
        (r'(\d{8})', '%Y%m%d'),
        (r'(\d{4}-\d{2})', '%Y-%m'),
        (r'(\d{6})', '%Y%m'),
    ]:
        m = re.search(regex, basename)
        if m:
            try:
                return datetime.strptime(m.group(1), fmt)
            except ValueError:
                continue

    return None


def check_configuration(config=None, debug=False):
    """
    DESCRIPTION
        configuration data will be checked
    """
    if not config:
        config = {}

    user = ''
    password = ''
    address = ''
    destination = ''
    source = ''
    port = 21
    db = None
    success = True

    if debug:
        print("  Checking configuration data")

    creddb = config.get('dbcredentials', '')

    if config.get('archivepath') == '' and creddb == '':
        print('Specify either a shortcut to the credential information of the database or a local path:')
        print('-- check file_download.py -h for more options and requirements')
        success = False
    if config.get('archivepath') == '' or config.get('archivepath') == '/archivepath':
        destination = tempfile.gettempdir()
    else:
        if not os.path.isdir(config.get('archivepath')):
            print("Destination directory {} not existing. Creating it".format(config.get('archivepath')))
            os.makedirs(config.get('archivepath'))
        destination = config.get('archivepath')
    config['destination'] = destination

    credtransfer = config.get('sourcecredentials')
    if not credtransfer == '':
        if debug:
            print("   - checking credentials for remote access")
        user = mpcred.lc(credtransfer, 'user')
        password = mpcred.lc(credtransfer, 'passwd')
        address = mpcred.lc(credtransfer, 'address')
        try:
            port = int(mpcred.lc(credtransfer, 'port'))
        except Exception:
            port = 21
        if debug:
            print("   -> done")
    config['rmuser'] = user
    config['rmpassword'] = password
    config['rmaddress'] = address

    source = ''
    protocol = config.get('protocol')
    if not protocol in ['', 'ftp', 'FTP']:
        if not port or port == 21:
            # assume default port for ssh/sftp
            port = 22
        source += protocol + "://"
        if user and not user == '':
            if password and not password == '':
                source += user + ":" + password + "@"
            else:
                source += user + "@"
        else:
            print(" file_download: did not find an appropriate user in credentials")
        if address and not address == '':
            source += address
        else:
            print(" file_download: did not find an appropriate address in credentials")

    config['rmport'] = port
    remotepath = config.get('sourcedatapath')
    if not remotepath == '':
        s = ""
        if isinstance(remotepath, dict):
            for i in remotepath:
                s = "{}:{}".format(i, remotepath[i])
            remotepath = s
        source += remotepath
    config['source'] = source

    if not protocol in ['', 'scp', 'ftp', 'SCP', 'FTP', 'html', 'rsync', 'sftp', 'SFTP']:
        print('Specify a valid protocol:')
        print('-- check file_download.py -h for more options and requirements')
        success = False

    walk = config.get('walksubdirs')
    if debug:
        print("   Walk through subdirs: {}".format(walk))
    if mm.get_bool(walk):
        if not protocol in ['', 'scp', 'SCP', 'rsync', 'sftp', 'SFTP']:
            print('   -> Walk mode only works for local directories, scp, rsync and sftp access.')
            print('   -> Switching walk mode off.')
            config['walksubdirs'] = False

    if not creddb == '':
        print("   Accessing local data bank ...")
        try:
            db = mm.connect_db(creddb)
        except Exception:
            db = None
    config['db'] = db

    if config.get('defaultuser'):
        try:
            uid = pwd.getpwnam(config.get('defaultuser'))[2]
            os.setuid(uid)
        except Exception:
            print("  User {} not existing - moving on".format(config.get('defaultuser')))

    dateformat = config.get('dateformat')
    filename = config.get('filenamestructure')
    if isinstance(filename, list):
        filename = ",".join(filename)
    config['filenamestruc'] = filename

    if dateformat == "" and filename == "":
        print('   Specify either a fileformat: -f myformat.dat or a dateformat -d "%Y",ctime !')
        print('   -- check file_download.py -h for more options and requirements')
        success = False
    if not dateformat in ['', 'ctime', 'mtime']:
        current = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            newdate = current.strftime(dateformat)
        except Exception:
            print('   Specify a valid datetime dateformat like "%Y-%m-%d"')
            print('   -- check file_download.py -h for more options and requirements')
            success = False
    if "%s" in filename and dateformat in ['', 'ctime', 'mtime']:
        print('   Specify a datetime dateformat for given placeholder in fileformat!')
        print('   -- check file_download.py -h for more options and requirements')
        success = False
    elif not "%s" in filename and "*" in filename and not dateformat in ['ctime', 'mtime']:
        print('   Specify either ctime or mtime for dateformat to be used with your give fileformat!')
        print('   -- check file_download.py -h for more options and requirements')
        success = False
    elif not "%s" in filename and not "*" in filename and not dateformat in [""]:
        print('   Given dateformat will be ignored!')
        print('   -- check file_download.py -h for more options and requirements')
        print('   -- continuing ...')

    if debug:
        print("  => Configuration checked - success")

    return config, success


def get_datelist(config=None, current=None, debug=False):
    if not current:
        current = datetime.now(timezone.utc).replace(tzinfo=None)
    if not config:
        config = {}
    if debug:
        print("   -> Obtaining timerange ...")
    datelist = []
    newcurrent = current
    dateformat = config.get('dateformat')
    depth = int(config.get('defaultdepth'))
    if not dateformat in ['', 'ctime', 'mtime']:
        for elem in range(depth):
            if dateformat == '%b%d%y':  # exception for MAGREC
                newdate = newcurrent.strftime(dateformat)
                datelist.append(newdate.upper())
            else:
                datelist.append(newcurrent.strftime(dateformat))
            newcurrent = current - timedelta(days=elem + 1)
    elif dateformat in ['ctime', 'mtime']:
        for elem in range(depth):
            datelist.append(newcurrent)
            newcurrent = current - timedelta(days=elem + 1)
    else:
        datelist = ['dummy']
    if depth == 0:
        # exception for Geoelectric
        newcurrent = current - timedelta(hours=1)
        datelist = [newcurrent.strftime('%Y-%m-%d %H')]

    print("   -> Dealing with time range:\n {}".format(datelist))

    return datelist


def create_transfer_list(config=None, datelist=None, debug=False):
    """
    DESCRIPTION
        Create a list of files to be transferred
        Define source based on 'protocol', 'remotepath', 'walk'
        protocols: '' (local disk), 'scp', 'sftp', 'ftp', 'rsync', 'html'

    RETURNS
        filelist (a list of remote filepaths to be transferred)
    """
    if not config:
        config = {}
    if not datelist:
        datelist = []

    if debug:
        print(" Getting filelists")
        print(" -------------------")

    protocol = config.get('protocol', '')
    source = config.get('source', '')
    remotepath = config.get('sourcedatapath')
    filename = config.get('filenamestruc')
    user = config.get('rmuser')
    password = config.get('rmpassword')
    address = config.get('rmaddress')
    port = config.get('rmport', 21)
    creddict = {
        'user': user,
        'password': password,
        'address': address,
        'port': port,
    }

    dateformat = config.get('dateformat')
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    filelist = []

    if protocol in ['ftp', 'FTP']:
        print("  Connecting to FTP")
        if debug:
            print(" - Getting filelist - by ftp ")
            print(" - connecting to {} on port {}".format(address, port))
        if not port == 21:
            ftp = ftplib.FTP()
            ftp.connect(address, port)
        else:
            ftp = ftplib.FTP(address)
        if debug:
            print(" - user: {} ".format(user))
        ftp.login(user, password)
        ftp.cwd(remotepath if remotepath else source)
        lines = []
        ftp.dir("", lines.append)
        ftp.close()
        for date in datelist:
            path = dir_extract(lines, filename, date, dateformat)
            if len(path) > 0:
                filelist.extend(path)

    elif protocol in ['sftp', 'SFTP']:
        if debug:
            print(" Connecting for SFTP to {}:{}".format(address, port))
        walk = mm.get_bool(config.get('walksubdirs'))
        filelist = sftp_getlist(
            remotepath,
            filename,
            datelist,
            dateformat,
            cred=creddict,
            walk=walk,
            debug=debug,
        )

    elif protocol in ['scp', 'SCP', 'rsync']:
        if debug:
            print(" Connecting for {}".format(protocol))
        pwd_required = True
        if protocol == 'rsync':
            pwd_required = False
            print("   Rsync requires passwordless ssh connection to remote system")
        base_prefix = remotepath.rstrip('/') if remotepath else '/'
        if not dateformat in ['', 'ctime', 'mtime']:
            for date in datelist:
                path = ssh_getlist(
                    remotepath, filename, date, dateformat, now,
                    cred=creddict, pwd_required=pwd_required, debug=debug
                )
                clean_path = [p.strip() for p in path if p.strip().startswith(base_prefix)]
                if len(clean_path) > 0:
                    filelist.extend(clean_path)
        else:
            raw_list = ssh_getlist(
                remotepath, filename, min(datelist), dateformat, max(datelist),
                cred=creddict, pwd_required=pwd_required, debug=debug
            )
            filelist = [p.strip() for p in raw_list if p.strip().startswith(base_prefix)]

    elif protocol == '':
        if debug:
            print(" Local directory access ")
        for date in datelist:
            path = walk_dir(source, filename, date, dateformat, debug=debug)
            if len(path) > 0:
                filelist.extend(path)

    elif protocol == 'html':
        print(filelist)
        print("  HTML access not supported - use MagPy directly to access webservices")

    print("Files to be transferred")
    print("-----------------------------")
    print(filelist)
    print("-----------------------------")

    return filelist


def obtain_data_files(config=None, filelist=None, debug=False):
    """
    DESCRIPTION
        Download data files and write either to raw directory or tmp (or to specified folder).
        Safely handles local and remote directory paths containing spaces, and derives
        date-based subdirectories ('Y', 'Ym', 'Yj') primarily from the filename.

    RETURNS
        localfilelist (a list with full paths to all files copied to the local filesystem)
    """
    if not config:
        config = {}
    if not filelist:
        filelist = []

    stationid = str(config.get('stationid') or '').strip()
    sensorid = str(config.get('sensorid') or '').strip()
    protocol = str(config.get('protocol') or '').strip()
    remotepath = str(config.get('sourcedatapath') or '').strip()
    destination = str(config.get('destination') or '').strip()
    usedatedir = str(config.get('subdirectory') or '').strip()
    deleteremote = config.get('deleteremote', False)
    user = str(config.get('rmuser') or '').strip()
    password = config.get('rmpassword')
    address = str(config.get('rmaddress') or '').strip()
    port = int(config.get('rmport') or 21)
    zipping = mm.get_bool(config.get('zipdata'))
    forcelocal = mm.get_bool(config.get('forcedirectory', False))
    dateformat = str(config.get('dateformat') or '').strip()
    filename_pattern = str(config.get('filenamestruc') or '').strip()

    sensid = ""
    ftp = None
    sftp = None
    ssh_sftp = None

    def createdestinationpath(basepath='', stationid='', sensorid='', datedir='', forcelocal=False):
        if (not stationid and not sensorid) or forcelocal:
            destpath = basepath
        elif not stationid:
            destpath = os.path.join(basepath, sensorid, 'raw')
        elif not sensorid:
            destpath = os.path.join(basepath, stationid.upper())
        else:
            destpath = os.path.join(basepath, stationid.upper(), sensorid, 'raw')

        if str(datedir) != '':
            destpath = os.path.join(destpath, str(datedir))
        return os.path.normpath(destpath)

    print("  Writing data to a local directory (or tmp)")

    if deleteremote in [True, 'True']:
        print("  IMPORTANT: deleting remote data has been activated")

    if debug:
        print("   Please Note: files will be copied to local filesystem even when debug is selected")

    localpathlist = []

    if protocol != '' or (protocol == '' and os.path.normpath(destination) != os.path.normpath(tempfile.gettempdir())):
        # Open the specific remote channel once
        if protocol in ['ftp', 'FTP']:
            ftp = ftplib.FTP()
            if port != 21:
                ftp.connect(address, port)
            else:
                ftp.connect(address)
            ftp.login(user, password)
            if remotepath:
                ftp.cwd(remotepath)

        elif protocol in ['sftp', 'SFTP']:
            sftp_port = 22 if port == 21 else port
            ssh_sftp, sftp = _open_sftp(address=address, port=sftp_port, user=user, password=password)

        for f in filelist:
            datedir = ''
            if debug:
                print("   Accessing file {}".format(f))

            if usedatedir in ['Y', 'Ym', 'Yj']:
                # 1. Primär Datum aus Dateinamen extrahieren (funktioniert für SFTP, FTP, SCP, lokal)
                tcheck = extract_date_from_filename(
                    f, filename_pattern=filename_pattern, dateformat=dateformat
                )

                # 2. Fallback auf Remote-/Lokal-mtime, falls im Dateinamen kein Datum enthalten ist
                if tcheck is None:
                    if protocol == '' and os.path.exists(f):
                        tcheck = datetime.fromtimestamp(os.path.getmtime(f))
                    elif protocol in ['sftp', 'SFTP'] and sftp is not None:
                        st_attr = sftp.stat(f)
                        tcheck = datetime.fromtimestamp(st_attr.st_mtime, tz=timezone.utc).replace(tzinfo=None)
                    else:
                        tcheck = datetime.now(timezone.utc).replace(tzinfo=None)

                fyear = tcheck.year
                fmonth = tcheck.month
                dirdoy = tcheck.strftime('%j')

                if usedatedir == 'Y':
                    datedir = str(fyear)
                elif usedatedir == 'Ym':
                    datedir = os.path.join(str(fyear), '{:02d}'.format(fmonth))
                elif usedatedir == 'Yj':
                    datedir = os.path.join(str(fyear), '{:03d}'.format(dirdoy))
                if debug:
                    print("date related subdirectory:", datedir)

            path = os.path.normpath(f)
            li = path.split(os.sep)

            if not sensorid and protocol not in ['ftp', 'FTP']:
                if len(li) >= 2:
                    sensid = li[-2].strip()
                if sensid == 'raw' and len(li) >= 3:
                    sensid = li[-3].strip()
            elif not sensorid and protocol in ['ftp', 'FTP']:
                sensid = os.path.basename(f).split('.')[0].rpartition('_')[0].strip()
            else:
                sensid = sensorid

            destpath = createdestinationpath(destination, stationid, sensid, datedir=datedir, forcelocal=forcelocal)
            if debug:
                print("Destinationpath:", destpath)

            filename_only = li[-1]
            destname = os.path.join(destpath, filename_only)

            os.makedirs(destpath, exist_ok=True)
            if debug:
                print("   -> write destination (for raw files): {} , {}".format(destpath, filename_only))

            if protocol in ['ftp', 'FTP']:
                with open(destname, 'wb') as fhandle:
                    ftp.retrbinary('RETR ' + f, fhandle.write)
                if deleteremote in [True, 'True']:
                    ftp.delete(f)

            elif protocol in ['sftp', 'SFTP']:
                sftp.get(f, destname)
                if deleteremote in [True, 'True']:
                    sftp.remove(f)

            elif protocol in ['scp', 'SCP']:
                scp_port = 22 if port == 21 else port
                prev_cwd = os.getcwd()
                try:
                    os.chdir(destpath)
                    mm.scptransfer(f"{user}@{address}:{f}", '.', password, timeout=600, port=scp_port)
                finally:
                    os.chdir(prev_cwd)

            elif protocol in ['rsync']:
                rsync_port = 22 if port == 21 else port
                rsync_cmd = ['rsync', '-avz', '-e', f'ssh -p {rsync_port}']
                if deleteremote in [True, 'True']:
                    rsync_cmd.append('--remove-source-files')
                remote_spec = f"{user}@{address}:{shlex.quote(f)}"
                rsync_cmd.extend([remote_spec, destpath])

                if debug:
                    print("Executing:", rsync_cmd)
                subprocess.run(rsync_cmd, check=False)

            elif protocol in ['html', 'HTML']:
                pass

            elif protocol == '':
                if not os.path.exists(destname) or not filecmp.cmp(f, destname, shallow=False):
                    copyfile(f, destname)
                    if deleteremote in [True, 'True']:
                        os.remove(f)
                else:
                    print("   -> raw file already existing - skipping write")

            if zipping:
                if debug:
                    print(" raw data will be zipped")
                dirname = os.path.dirname(destname)
                oldname = os.path.basename(destname)
                pname = os.path.splitext(oldname)
                if pname[1].lower() not in [".zip", ".gz"]:
                    zipname = pname[0] + '.zip'
                    zip_full_path = os.path.join(dirname, zipname)
                    with zipfile.ZipFile(zip_full_path, 'w') as myzip:
                        myzip.write(destname, oldname, zipfile.ZIP_DEFLATED)
                    os.remove(destname)
                    destname = zip_full_path
                else:
                    if debug:
                        print(" data is zipped already")

            localpathlist.append(destname)

        if protocol in ['ftp', 'FTP'] and ftp:
            ftp.close()
        if protocol in ['sftp', 'SFTP']:
            if sftp:
                sftp.close()
            if ssh_sftp:
                ssh_sftp.close()
    else:
        localpathlist = [os.path.normpath(elem) for elem in filelist]

    if debug:
        print("   => all files are now on local system: {}".format(localpathlist))

    return localpathlist


def write_data(config=None, localpathlist=None, debug=False):
    """
    DESCRIPTION
        Read local data and write to database and/or archive.
        Handles directory paths containing spaces safely.

    RETURNS
        bool: True if all operations succeeded, False otherwise.
    """
    success = True
    if not config:
        config = {}
    if not localpathlist:
        localpathlist = []
    print("  Writing data to database and/or archive")

    db = config.get('db')
    stationid = str(config.get('stationid', '')).strip()
    sensorid = str(config.get('sensorid', '')).strip()
    force = str(config.get('forcerevision', '')).strip()
    subdirectory = str(config.get('writedirectory', '')).strip()
    writemode = str(config.get('writemode', 'replace')).strip()
    if writemode not in ['replace', 'overwrite']:
        writemode = 'replace'

    def merge_two_dicts(x, y):
        z = x.copy()
        z.update(y)
        return z

    for f in localpathlist:
        f_clean = os.path.normpath(str(f).strip())
        data = DataStream()

        try:
            abs_file = os.path.abspath(f_clean)
            file_dir = os.path.dirname(abs_file)
            file_name = os.path.basename(abs_file)

            if os.path.isdir(file_dir):
                prev_cwd = os.getcwd()
                try:
                    os.chdir(file_dir)
                    data = read(file_name)
                finally:
                    os.chdir(prev_cwd)
            else:
                data = read(f_clean)
        except Exception as e:
            print(f" !! Error reading '{f_clean}': {e}")
            if debug:
                traceback.print_exc()
            data = DataStream()

        if data.length()[0] > 0:
            if debug:
                print(" Dealing with {}. Length = {}".format(f_clean, data.length()[0]))
                print(" -------------------------------")
                print(" data looks like: ", data.ndarray)

            statiddata = str(data.header.get('StationID', '')).strip()

            if stationid != '':
                if statiddata != stationid and statiddata != '':
                    print("   StationID's from file and provided one (or dir) are different!")
                    print("   Using provided value")
                data.header['StationID'] = stationid.upper()
            else:
                if statiddata == '':
                    print("   Could not find station ID in datafile")
                    print("   Please provide by using -t stationid")
                    success = False
                    continue
                data.header['StationID'] = statiddata.upper()

            if debug:
                print("  -> Using StationID", data.header.get('StationID'))

            sensiddata = str(data.header.get('SensorID', '')).strip()

            if sensorid != '':
                if sensiddata != sensorid and sensiddata != '':
                    print("   SensorID's from file and provided one (or dir) are different!")
                    print("   Using provided value")
                data.header['SensorID'] = sensorid
            else:
                if sensiddata == '':
                    print("   Could not find sensor ID in datafile")
                    print("   Please provide in configuration or by using -s sensorid")
                    success = False
                    continue
                data.header['SensorID'] = sensiddata

            fixsensorid = str(data.header.get('SensorID', '')).strip()

            if debug:
                print("  -> Using SensorID", fixsensorid)

            if config.get(fixsensorid):
                comments = []
                offdict = {}
                comment = data.header.get('DataComments')
                if comment:
                    comments.append(comment)
                print("  Found modification parameters - applying ...")
                paradict = config.get(fixsensorid)
                if paradict.get('defaulttimecolumn') == 'sectime':
                    print("    -> secondary time column of raw data will be used as primary")
                    data = data.use_sectime()
                    comm1 = "secondary time colum moved to primary"
                    comments.append(comm1)
                keylist = data._get_key_headers()
                keylist.extend(['time', 'sectime'])
                for key in keylist:
                    offset = paradict.get(key)
                    if offset:
                        try:
                            offset = float(offset)
                            if offset and key in ['time', 'sectime']:
                                offdict[key] = timedelta(seconds=offset)
                            elif offset:
                                offdict[key] = offset
                            comm = "applied an offset of {} to column {}".format(offset, key)
                            comments.append(comm)
                            print("    -> offset of {} applied to {}".format(offset, key))
                        except Exception as e:
                            print(f"    -> failure applying offset for {key}: {e}")
                if offdict:
                    if debug:
                        print("    applying offsets: {}".format(offdict))
                    data = data.offset(offdict)

                if len(comments) > 1:
                    newcomment = ", ".join(comments)
                    data.header['DataComments'] = newcomment
                elif len(comments) > 0:
                    newcomment = comments[0]
                    data.header['DataComments'] = newcomment
                print("  => modifications done")

            datainfoid = str(data.header.get('DataID', '')).strip()
            if force:
                if not datainfoid:
                    datainfoid = "{}_{}".format(fixsensorid, str(force).zfill(4))
                    if debug:
                        print("Using DataID: {}".format(datainfoid))

            if datainfoid and db is not None:
                existheader = db.fields_to_dict(datainfoid)
                data.header = merge_two_dicts(existheader, data.header)

            if not debug and mm.get_bool(config.get('writedatabase')):
                print("  {}: Adding {} data points to DB now".format(fixsensorid, data.length()[0]))

                if not len(data.ndarray[0]) > 0:
                    data = data.linestruct2ndarray()
                if len(data.ndarray[0]) > 0:
                    try:
                        if force != '':
                            tabname = "{}_{}".format(fixsensorid, str(force).zfill(4))
                            print(" - Force option chosen: forcing data to table {}".format(tabname))
                            print("   IMPORTANT: general database meta information will not be updated")
                            db.write(data, tablename=tabname)
                        else:
                            db.write(data)
                    except Exception as e:
                        print(f" !! Error when writing '{f_clean}' to database: {e}")
                        if debug:
                            traceback.print_exc()
                        success = False
            elif debug:
                print("  DEBUG selected - no database written")

            if not debug and mm.get_bool(config.get('writearchive')):
                if force:
                    base_archive = str(config.get('archivepath', '')).strip()
                    if not base_archive:
                        print(" !! Error: archivepath is not configured")
                        success = False
                        continue

                    active_stationid = str(data.header.get('StationID', stationid)).strip().upper()
                    archivepath = os.path.normpath(
                        os.path.join(base_archive, active_stationid, fixsensorid, datainfoid)
                    )

                    if config.get('archiveformat'):
                        print("  {}: Writing {} data points archive".format(fixsensorid, data.length()[0]))
                        if fixsensorid.startswith("LEMI"):
                            data = data._drop_column('str1')

                        if archivepath:
                            try:
                                target_dir = os.path.join(archivepath, subdirectory) if subdirectory else archivepath
                                os.makedirs(target_dir, exist_ok=True)

                                prev_cwd = os.getcwd()
                                try:
                                    os.chdir(archivepath)
                                    data.write(
                                        '.',
                                        filenamebegins=datainfoid + '_',
                                        format_type=config.get('archiveformat'),
                                        mode=writemode,
                                        subdirectory=subdirectory
                                    )
                                finally:
                                    os.chdir(prev_cwd)
                            except Exception as e:
                                print(f" !! Error when writing archive to '{archivepath}': {e}")
                                if debug:
                                    traceback.print_exc()
                                success = False
                else:
                    print("  Writing to archive requires forcerevision")
            elif debug:
                print("  DEBUG selected - no archive written")

    return success


def main(argv):
    version = "2.1.0"
    conf = ''
    etime = ''
    deptharg = ''
    writedbarg = ''
    writearchivearg = ''
    hostname = socket.gethostname().upper()
    statusmsg = {}
    debug = False
    filelist = []
    localpathlist = []
    proxies = {}

    try:
        opts, args = getopt.getopt(
            argv, "hc:e:d:w:a:D",
            ["configuration=", "endtime=", "depth=", "writedb=", "writearchive=", "debug="]
        )
    except getopt.GetoptError:
        print('file_download.py -c <configuration> -e <endtime> -d <depth>')
        sys.exit(2)
    for opt, arg in opts:
        if opt == '-h':
            print('-------------------------------------')
            print('Description:')
            print('file_download.py reads data from various sources ')
            print('and uploads data to a data bank.')
            print('Filtering and archiving is done using "cleanup".')
            print('-------------------------------------')
            print('Usage:')
            print('file_download.py -c <configuration> -e <endtime> -d <depth>')
            print('-------------------------------------')
            print('Options:')
            print('-c            : configuration file')
            print('-e            : endtime')
            print('-d            : depth: 1 means today, 2 today and yesterday, 3 last three days, etc')
            print('-w            : write to database')
            print('-a            : write to archive')
            print('-------------------------------------')
            sys.exit()
        elif opt in ("-c", "--configuration"):
            conf = arg
        elif opt in ("-e", "--endtime"):
            etime = arg
        elif opt in ("-d", "--depth"):
            try:
                deptharg = int(arg)
                if not deptharg >= 1:
                    print("provided depth needs to be positive")
                    sys.exit()
            except Exception:
                print("depth needs to be an integer")
                sys.exit()
        elif opt in ("-w", "--writedb"):
            writedbarg = arg
        elif opt in ("-a", "--writearchive"):
            writearchivearg = arg
        elif opt in ("-D", "--debug"):
            debug = True

    print("Running file_download - version {}".format(version))
    print("-------------------------------")

    name = "{}-file-download-{}".format(hostname, os.path.split(conf)[1].split('.')[0])
    statusmsg[name] = 'file_download successfully finished'

    if conf == '':
        print('Specify a path to a configuration file using the -c option:')
        print('-- check archive.py -h for more options and requirements')
        sys.exit()
    else:
        if os.path.isfile(conf):
            print("  Read file with GetConf")
            config = mm.get_conf(conf)
            print("   -> configuration data extracted")
        else:
            print('Specify a valid path to a configuration file using the -c option:')
            print('-- check archive.py -h for more options and requirements')
            sys.exit()

    if etime == '':
        current = datetime.now(timezone.utc).replace(tzinfo=None)
    else:
        current = testtime(etime)

    config, success = check_configuration(config=config, debug=debug)

    if not success:
        statusmsg[name] = 'invalid configuration data - aborting'
    else:
        if writearchivearg:
            config['writearchive'] = mm.get_bool(writearchivearg)
        if writedbarg:
            config['writedatabase'] = mm.get_bool(writedbarg)
        if deptharg:
            config['defaultdepth'] = deptharg

        datelist = get_datelist(config=config, current=current, debug=debug)

        try:
            filelist = create_transfer_list(config=config, datelist=datelist, debug=debug)
            moveon = True
        except Exception as e:
            if debug:
                traceback.print_exc()
            print(f"Error obtaining remote file list: {e}")
            statusmsg[name] = 'could not obtain remote file list - aborting'
            moveon = False

        if moveon:
            try:
                localpathlist = obtain_data_files(config=config, filelist=filelist, debug=debug)
            except Exception as e:
                if debug:
                    traceback.print_exc()
                print(f"Error downloading files: {e}")
                statusmsg[name] = 'getting local file list failed - check permission'
                localpathlist = []

            if config.get('db') and len(localpathlist) > 0 and (
                mm.get_bool(config.get('writedatabase')) or mm.get_bool(config.get('writearchive'))
            ):
                succ = write_data(config=config, localpathlist=localpathlist, debug=debug)
                if not succ:
                    statusmsg[name] = 'could not write data - check logfile'

    receiver = config.get('notification')
    receiverconf = config.get('notificationconf')
    logpath = config.get('logpath')

    if config.get('https'):
        proxies['https'] = config.get('https')
    if config.get('http'):
        proxies['http'] = config.get('http')

    if debug:
        print(statusmsg)
    else:
        martaslog = ml(logfile=logpath, receiver=receiver, proxies=proxies)
        martaslog.telegram['config'] = receiverconf
        martaslog.msg(statusmsg)

    print("----------------------------------------------------------------")
    print("file_download finished")
    print("----------------------------------------------------------------")
    if statusmsg[name] == 'file_download successfully finished':
        print("SUCCESS")
    else:
        print("FAILURE")


if __name__ == "__main__":
    main(sys.argv[1:])