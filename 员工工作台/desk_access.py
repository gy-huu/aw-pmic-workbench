"""Local browser access. No credentials in the workspace, logs or URL query string."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
import re
import secrets
import threading
import time

LIFETIME = 12 * 60 * 60
GRANT_LIFETIME = 60
_CLOCK_SKEW = 2
PROOF_HEADER = "X-AW-Session"
_TAG = re.compile(r"[0-9a-f]{32}")
_ORIGIN = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}")


def require(ok):
    if not ok:
        raise ValueError("本机授权无效或已过期，请从启动器重新打开。")


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _user_data(data: bytes, *, decrypt: bool, limit=4096) -> bytes:
    """Use current-user Windows DPAPI. No machine-wide scope, prompts or file fallback."""
    require(os.name == "nt" and 0 < len(data) <= limit)
    lib = ctypes.WinDLL("crypt32", use_last_error=True)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = _Blob(len(data),buf)
    dest = _Blob()
    api = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    api.argtypes = [ctypes.POINTER(_Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,
                    ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(_Blob)]
    api.restype = wintypes.BOOL
    require(api(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)))
    try:
        require(0 < dest.size <= limit)
        return ctypes.string_at(dest.data, dest.size)
    finally:
        free(dest.data)


def windows_ticket(origin, generation):
    require(_ORIGIN.fullmatch(origin) and isinstance(generation, str) and _TAG.fullmatch(generation))
    data=json.dumps(["aw.local.desktop.v1", origin, generation, int(time.time()),secrets.token_hex(16)],
                    separators=(",",":")).encode()
    return "D." + base64.urlsafe_b64encode(_user_data(data,decrypt=False)).decode("ascii")


def desktop_url(origin, health):
    require(health.get("service") == "staff-desk-v1" and health.get("access") == "owner-v1")
    return origin + "/entry#" + windows_ticket(origin,health.get("generation"))


class Access:
    def __init__(self, origin):
        require(_ORIGIN.fullmatch(origin))
        self.origin = origin
        self.generation = secrets.token_hex(16)
        self.cookie = "awdesk_" + origin.rsplit(":",1)[1]
        self.lock=threading.Lock()
        self.tickets={}
        self.used={}
        self.live={}

    def _reap(self,now):
        self.tickets={k:v for k,v in self.tickets.items() if v>now}
        self.used={k:v for k,v in self.used.items() if v>now}
        self.live={k:v for k,v in self.live.items() if v[1]>now}

    def issue(self):
        """Only the owner process can create an in-memory entry ticket. No HTTP issuance route."""
        with self.lock:
            now=time.monotonic()
            self._reap(now)
            require(len(self.tickets)<64)
            ticket="M."+secrets.token_urlsafe(32)
            self.tickets[ticket]=now+GRANT_LIFETIME
            return ticket

    def _open_windows(self, ticket):
        try:
            blob=base64.b64decode(ticket[2:].encode("ascii"),altchars=b"-_",validate=True)
            message=json.loads(_user_data(blob,decrypt=True))
            require(type(message) is list and message[:3]==["aw.local.desktop.v1",self.origin,self.generation])
            stamp,nonce=message[3:]
            require(type(stamp) is int and -_CLOCK_SKEW <= time.time() - stamp < GRANT_LIFETIME)
            require(isinstance(nonce,str) and _TAG.fullmatch(nonce))
            return nonce
        except (OSError, ValueError, TypeError, IndexError, RecursionError):
            raise ValueError("请从当前 Windows 账号的工作台启动器重新进入。") from None

    def redeem(self,ticket):
        require(type(ticket) is str and 20<len(ticket)<3500)
        nonce=self._open_windows(ticket) if ticket.startswith("D.") else None
        with self.lock:
            now=time.monotonic()
            self._reap(now)
            if nonce:
                require(nonce not in self.used and len(self.used)<128)
                self.used[nonce] = now + GRANT_LIFETIME + _CLOCK_SKEW + 1
            else:
                require(self.tickets.pop(ticket,0)>now)
            if len(self.live)>=32:
                self.live.pop(next(iter(self.live)))
            handle,proof=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
            self.live[handle]=(proof,now+LIFETIME)
            return {"Cookie":self.cookie+"="+handle, PROOF_HEADER:proof}

    def valid(self,headers,*,revoke=False):
        values=headers.get_all(PROOF_HEADER,[])
        raw=headers.get_all("Cookie",[])
        if len(raw)!=1 or len(values)!=1 or not re.fullmatch(r"[A-Za-z0-9_-]{43}",values[0]):
            return False
        # Other loopback apps share this cookie header, including duplicate names across paths.
        with self.lock:
            for chunk in raw[0].split(";"):
                name, eq, val = chunk.partition("=")
                if not eq or name.strip() != self.cookie:
                    continue
                key = val.strip()
                if not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", key):
                    continue
                pair = self.live.get(key)
                if not pair or pair[1] <= time.monotonic() or not secrets.compare_digest(pair[0], values[0]):
                    continue
                if revoke:
                    del self.live[key]
                return True
        return False


class Preview:
    """One explicit transfer, two authenticated windows. No shared login, credentials or application DB."""
    def __init__(self, origin):
        import hashlib
        self.digest=lambda value:hashlib.sha256(value.encode("utf-8")).hexdigest()
        self.origin=origin
        self.lock=threading.Lock()
        self.channels={}
        self.seen={}

    def check(self,peer,nonce):
        require(os.name=="nt" and type(peer) is str and _ORIGIN.fullmatch(peer) and peer!=self.origin
                and _ORIGIN.fullmatch(self.origin) and type(nonce) is str and _TAG.fullmatch(nonce))

    def seal(self,peer,nonce,kind,payload):
        self.check(peer,nonce)
        data=json.dumps(["aw.preview.v1", self.origin,peer,nonce,kind,int(time.time()),secrets.token_hex(16),payload],
            ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf8")
        require(len(data)<=262144)
        return base64.b64encode(_user_data(data,decrypt=False,limit=300000)).decode("ascii")

    def _reap(self):
        now=time.monotonic()
        self.channels={k:v for k,v in self.channels.items() if v[-1]>now}
        self.seen={k:v for k,v in self.seen.items() if v>now}

    def unseal(self,peer,nonce,kind,raw):
        self.check(peer,nonce)
        require(type(raw) is str and 0<len(raw)<400000)
        try:
            blob=base64.b64decode(raw,validate=True)
            message=json.loads(_user_data(blob,decrypt=True,limit=300000))
            require(type(message) is list and len(message)==8 and message[:5]==["aw.preview.v1",peer,self.origin,nonce,kind])
            stamp,unique,payload=message[5:]
            require(type(stamp) is int and 0<=time.time()-stamp<90 and _TAG.fullmatch(unique) and type(payload) is dict)
        except (OSError, TypeError, ValueError, RecursionError):
            raise ValueError("预览凭据不匹配或已失效，请核对本机账号与版本。") from None
        with self.lock:
            self._reap()
            require(unique not in self.seen and len(self.seen)<512)
            self.seen[unique]=time.monotonic()+100
        return payload

    def link(self,nonce,actor,sha):
        require(_TAG.fullmatch(nonce) and re.fullmatch("[a-f0-9]{64}",sha))
        with self.lock:
            self._reap()
            require(nonce not in self.channels and len(self.channels)<64)
            self.channels[nonce]=(self.digest(actor),sha,time.monotonic()+7200)

    def verify(self,nonce,actor,sha):
        with self.lock:
            self._reap()
            value=self.channels.get(nonce)
            require(value is not None and secrets.compare_digest(value[0],self.digest(actor)) and value[1]==sha)
