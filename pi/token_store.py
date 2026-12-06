"""Per-board token persistence. On Windows the cache uses user-bound DPAPI."""
import os, pathlib, secrets, stat, re, json, base64, tempfile

TOKEN_RE = re.compile(r'[0-9a-f]{24,64}\Z')

def server_token(path):
    p=pathlib.Path(path)
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent=p.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        raise PermissionError('Token directory must be owned by server user and mode 0700: '+str(p.parent))
    flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK
    try:
        fd=os.open(p,flags)
    except FileNotFoundError:
        try:
            fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        except FileExistsError:
            return server_token(p)
        token=secrets.token_hex(24)
        with os.fdopen(fd,'w') as f:
            f.write(token+'\n');f.flush();os.fsync(f.fileno())
        return token
    with os.fdopen(fd,'r') as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_mode&0o077:
            raise PermissionError('Token file must be owned by server user and mode 0600: '+str(p))
        token=f.read(256).strip()
    if not TOKEN_RE.fullmatch(token):raise ValueError('Invalid token file: '+str(p))
    return token

def _dpapi(data,protect):
    if os.name!='nt':raise OSError('Token saving requires Windows DPAPI')
    import ctypes as c
    from ctypes import wintypes as w
    class Blob(c.Structure):
        _fields_=[('cbData',w.DWORD),('pbData',c.POINTER(c.c_ubyte))]
    buf=(c.c_ubyte*len(data)).from_buffer_copy(data)
    inp=Blob(len(data),c.cast(buf,c.POINTER(c.c_ubyte)));out=Blob()
    crypt=c.WinDLL('crypt32',use_last_error=True);kernel=c.WinDLL('kernel32',use_last_error=True)
    common=[c.POINTER(Blob), c.c_void_p, c.POINTER(Blob), c.c_void_p,c.c_void_p,w.DWORD,c.POINTER(Blob)]
    fn=crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes=common;fn.restype=w.BOOL
    kernel.LocalFree.argtypes=[c.c_void_p];kernel.LocalFree.restype=c.c_void_p
    if not fn(c.byref(inp),None,None,None,None,1,c.byref(out)):raise c.WinError(c.get_last_error())
    try:return c.string_at(out.pbData,out.cbData)
    finally:kernel.LocalFree(c.cast(out.pbData,c.c_void_p))

def _cache_path(url):
    import hashlib
    base=pathlib.Path(os.environ.get('LOCALAPPDATA') or pathlib.Path.home())/'M3SEN'/'DSMC'
    return base/(hashlib.sha256(url.encode()).hexdigest()+'.token')

def save_token(url,token):
    if not TOKEN_RE.fullmatch(token):raise ValueError('Invalid token format')
    p=_cache_path(url);p.parent.mkdir(parents=True,exist_ok=True)
    data=_dpapi(json.dumps({'url':url,'token':token}).encode(),True)
    fd,name=tempfile.mkstemp(dir=p.parent,prefix='token-')
    try:
        with os.fdopen(fd,'wb') as f:f.write(data)
        os.replace(name,p)
    finally:
        if os.path.exists(name):os.unlink(name)

def load_token(url):
    p=_cache_path(url)
    try:data=p.read_bytes()
    except FileNotFoundError:return ''
    d=json.loads(_dpapi(data,False))
    if d.get('url')!=url or not TOKEN_RE.fullmatch(d.get('token','')):raise ValueError('Stored token invalid')
    return d['token']

def forget_token(url):
    try:_cache_path(url).unlink()
    except FileNotFoundError:pass
