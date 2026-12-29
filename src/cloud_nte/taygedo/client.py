"""HTTP protocol for the Taygedo app, NTE web view and cloud balance."""

import base64
import hashlib
import secrets
import string
import time
import uuid

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

LAOHU = "https://user.laohu.com"
BBS = "https://bbs-api.tajiduo.com"
LAOHU_KEY = "5fd254cc0c8740d7a57376415ce40ede"
CLOUD_KEY = "f1b7f11fc3774f898e387368cce4da04"
VERSION = "1.2.5"
EXPIRED = {"401", "402", "4011", "10004"}


class Rejected(Exception):
    """Never propagate a remote message or request into the UI."""


class Expired(Rejected):
    pass


def fingerprint():
    return dict(
        deviceid=secrets.token_hex(16).upper(),
        openudid=str(uuid.uuid4()).upper(),
        vendorid=str(uuid.uuid4()).upper(),
    )


def sign(params, key=LAOHU_KEY):
    values = "".join(str(params[k]) for k in sorted(params))
    return hashlib.md5((values + key).encode()).hexdigest()


def ds(timestamp=None, nonce=None):
    timestamp = timestamp if timestamp is not None else int(time.time())
    nonce = nonce or "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
    digest = hashlib.md5(f"{timestamp}{nonce}{VERSION}pUds3dfMkl".encode()).hexdigest()
    return f"{timestamp},{nonce},{digest}"


def encrypt(value):
    pad = padding.PKCS7(128).padder()
    cipher = Cipher(algorithms.AES(LAOHU_KEY[-16:].encode()), modes.ECB()).encryptor()
    data = cipher.update(pad.update(value.encode()) + pad.finalize()) + cipher.finalize()
    return base64.b64encode(data).decode()


def decode(response, signing=False):
    if str(response.status_code) in EXPIRED:
        raise Expired
    body = response.json()
    if not isinstance(body, dict):
        raise Rejected
    code = str(body.get("code"))
    if code in EXPIRED:
        raise Expired
    if signing and (code == "5052" or "已签" in str(body.get("msg") or body.get("message"))):
        return {"data": {"already": True}}
    if not response.is_success or code != "0" or body.get("ok") is False:
        raise Rejected
    return body


class Client:
    def __init__(self, http: httpx.AsyncClient, device: dict, credentials: dict):
        self.http = http
        self.device = device
        self.did = device["deviceid"]
        self.auth = credentials
        self.invalid = False
        self.renewed = False
        self.renewal_error: httpx.HTTPError | None = None

    async def laohu(self, path, params, *, cloud=False):
        if cloud:
            ua = "okhttp/3.12.1"
        else:
            ua = "HTAssistant/1.2.2 (iPhone; iOS 26.1; Scale/3.00)"
            params.update(
                adid=self.did,
                adm="",
                appId="10551",
                bid="com.pwrd.htassistant",
                channelId="2",
                deviceId=self.did,
                iOSAppOnMac="0",
                mac=self.did,
                openudid=self.device["openudid"],
                vendorid=self.device["vendorid"],
                osType="1",
                sdkVersion="4.131.0",
                version="1.2.2",
                t=str(int(time.time() * (1000 if path.startswith("/openApi") else 1))),
            )
        params["sign"] = sign(params, CLOUD_KEY if cloud else LAOHU_KEY)
        response = await self.http.post(LAOHU + path, data=params, headers={"User-Agent": ua})
        return decode(response).get("result") or {}

    async def send_sms(self, phone):
        await self.laohu(
            "/m/newApi/sendPhoneCaptchaWithOutLogin",
            dict(areaCodeId="1", cellphone=phone, type="18"),
        )

    async def login(self, phone, *, password=None, sms=None):
        params = dict(
            deviceModel="iPhone",
            deviceName="iPhone",
            deviceSys="26.1",
            deviceType="iPhone17,2",
            idfa=str(uuid.UUID(int=0)),
        )
        if password:
            path = "/openApi/secureLogin"
            params.update(username=encrypt(phone), password=encrypt(password))
        else:
            path = "/openApi/sms/new/login"
            params.update(areaCodeId="1", type="18", cellphone=encrypt(phone), captcha=encrypt(sms))
        result = await self.laohu(path, params)
        if not isinstance(result, dict) or not result.get("token") or not result.get("userId"):
            raise Rejected
        data = await self.request(
            "/usercenter/api/login",
            "",
            dict(token=result["token"], userIdentity=str(result["userId"]), appId="10551"),
        )
        self.update_tokens(data)
        self.auth.update(
            phone=phone,
            password=password,
            laohu_token=result["token"],
            userId=str(result["userId"]),
        )

    def update_tokens(self, data):
        if not isinstance(data, dict) or not all(
            isinstance(data.get(k), str) and data[k].isascii() and data[k].isprintable()
            for k in ("accessToken", "refreshToken")
        ):
            raise Rejected
        self.auth.update(
            accessToken=data["accessToken"],
            refreshToken=data["refreshToken"],
            uid=str(data.get("uid") or self.auth.get("uid", "0")),
        )

    async def request(self, path, token, form=None, query=None):
        headers = {"Authorization": token, "Accept": "application/json, text/plain, */*"}
        if path.startswith("/apihub/awapi/"):
            origin = "https://webstatic.tajiduo.com"
            headers.update(
                Origin=origin,
                Referer=origin + "/",
                **{"User-Agent": "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Mobile/15E148"},
            )
        else:
            headers.update(
                ds=ds(),
                platform="android",
                appversion=VERSION,
                deviceid=self.did,
                uid=self.auth.get("uid", "0") if token else "0",
                **{"User-Agent": "okhttp/4.12.0"},
            )
            if path in ("/usercenter/api/login", "/usercenter/api/refreshToken"):
                headers.update(
                    {"debug-uid": "3", "Content-Type": "application/x-www-form-urlencoded"}
                )
        response = await self.http.request(
            "GET" if form is None else "POST", BBS + path, headers=headers, params=query, data=form
        )
        return decode(response, path in ("/apihub/api/signin", "/apihub/awapi/sign")).get("data")

    async def renew(self):
        if self.renewal_error:
            raise self.renewal_error
        if self.renewed:
            self.invalid = True
            raise Expired
        try:
            if self.auth.get("password"):
                await self.login(self.auth["phone"], password=self.auth["password"])
            elif self.auth.get("refreshToken"):
                self.update_tokens(
                    await self.request(
                        "/usercenter/api/refreshToken", self.auth["refreshToken"], {}
                    )
                )
            else:
                raise Expired
        except httpx.HTTPError as error:
            # A timeout leaves the login state unknown. Defer renewal until the next run.
            self.renewal_error = error
            raise
        except Rejected:
            self.invalid = True
            raise Expired from None
        self.renewed = True

    async def bbs(self, path, form=None, **query):
        if self.invalid:
            raise Expired
        while True:
            try:
                return await self.request(path, self.auth["accessToken"], form, query)
            except Expired:
                await self.renew()

    async def cloud(self):
        if not self.auth.get("laohu_token"):
            if not self.auth.get("password"):
                return None
            await self.renew()
        for attempt in range(2):
            try:
                return await self.laohu(
                    "/cloud/game/getUserInfo",
                    dict(
                        appId="10597",
                        deviceId=self.did,
                        deviceType="Pixel 8",
                        deviceName="Pixel 8",
                        deviceModel="Pixel 8",
                        deviceSys="14",
                        channelId="9",
                        t=str(int(time.time())),
                        version="1.1.0",
                        sdkVersion="1.34.0",
                        network="wifi",
                        provider="0",
                        idfa="",
                        bid="com.pwrd.cloud.yh.laohu",
                        userId=self.auth["userId"],
                        token=self.auth["laohu_token"],
                    ),
                    cloud=True,
                )
            except Expired:
                self.auth.pop("laohu_token", None)
                if not self.auth.get("password"):
                    return None
                if attempt or self.renewed:
                    raise
                await self.renew()
