#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""集保籌碼瀏覽器(本機網頁版)。輸入代號即時產圖;已查過的記在 chips_cache/;
會自動偵測集保新週並更新;支援「我的最愛」加入時點報酬追蹤。零相依(標準庫)。"""
import sys, re, time, json, os, threading, webbrowser
import urllib.request, urllib.parse, urllib.error, http.cookiejar, http.server
from datetime import datetime, timedelta

import base64
OUTDIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", OUTDIR)
CACHE = os.path.join(DATA_DIR, "chips_cache")
os.makedirs(CACHE, exist_ok=True)
FAVFILE = os.path.join(DATA_DIR, "favorites.json")
AUTH = os.environ.get("APP_PASSWORD", "")
BASE = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
LBL = ["1-999","1,000-5,000","5,001-10,000","10,001-15,000","15,001-20,000",
       "20,001-30,000","30,001-40,000","40,001-50,000","50,001-100,000",
       "100,001-200,000","200,001-400,000","400,001-600,000","600,001-800,000",
       "800,001-1,000,000","1,000,001以上"]

# ---- GitHub 私有 repo 當持久倉庫(存「我的最愛」+「查過的歷史/快取」) ----
# 只有同時設了環境變數 GH_TOKEN 與 GH_REPO 才啟用;沒設就跟原本一樣純本地。
GH_TOKEN  = os.environ.get("GH_TOKEN", "")
GH_REPO   = os.environ.get("GH_REPO", "")       # 例 "kuhper/tdcc-chip-data"
GH_BRANCH = os.environ.get("GH_BRANCH", "main")
GH_ON     = bool(GH_TOKEN and GH_REPO)
_GH_SHA   = {}
_GH_LOCK  = threading.Lock()

def _gh_api(method, path, payload=None):
    url = "https://api.github.com/repos/%s/%s" % (GH_REPO, path)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + GH_TOKEN)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "tdcc-chip-viewer")
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read().decode("utf-8")
    return json.loads(body) if body else {}

def _gh_rel(local_path):
    return os.path.relpath(local_path, DATA_DIR).replace(os.sep, "/")

def gh_get_file(relpath):
    try:
        j = _gh_api("GET", "contents/%s?ref=%s" % (relpath, GH_BRANCH))
    except urllib.error.HTTPError as e:
        if e.code == 404: return None, None
        raise
    sha = j.get("sha")
    if sha: _GH_SHA[relpath] = sha
    return base64.b64decode(j.get("content", "") or ""), sha

def gh_list_dir(relpath):
    try:
        j = _gh_api("GET", "contents/%s?ref=%s" % (relpath, GH_BRANCH))
    except urllib.error.HTTPError as e:
        if e.code == 404: return []
        raise
    return [it["name"] for it in j if isinstance(it, dict) and it.get("type") == "file"]

def gh_pull_all():
    if not GH_ON: return
    n = 0
    try:
        c, _ = gh_get_file("favorites.json")
        if c is not None:
            with open(FAVFILE, "wb") as fh: fh.write(c)
            n += 1
        for name in gh_list_dir("chips_cache"):
            if not name.endswith(".json"): continue
            c, _ = gh_get_file("chips_cache/" + name)
            if c is not None:
                with open(os.path.join(CACHE, name), "wb") as fh: fh.write(c)
                n += 1
        print("  [GitHub] 從倉庫拉回 %d 個檔案" % n)
    except Exception as e:
        print("  [GitHub] 拉取失敗，改用本地：%s" % e)

def gh_push_file(local_path):
    if not GH_ON: return
    relpath = _gh_rel(local_path)
    try:
        with open(local_path, "rb") as fh: raw = fh.read()
        payload = {"message": "update %s" % relpath,
                   "content": base64.b64encode(raw).decode("ascii"),
                   "branch": GH_BRANCH}
        with _GH_LOCK:
            sha = _GH_SHA.get(relpath)
            if sha: payload["sha"] = sha
            try:
                j = _gh_api("PUT", "contents/%s" % relpath, payload)
            except urllib.error.HTTPError as e:
                if e.code in (409, 422):          # sha 過期，重抓一次再存
                    _c, _s = gh_get_file(relpath)
                    if _s: payload["sha"] = _s
                    j = _gh_api("PUT", "contents/%s" % relpath, payload)
                else:
                    raise
            _GH_SHA[relpath] = j["content"]["sha"]
    except Exception as e:
        print("  [GitHub] 上傳 %s 失敗（已存本地，下次會再試）：%s" % (relpath, e))

def make_opener():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.addheaders = [("User-Agent","Mozilla/5.0"),("Referer",BASE),
                     ("Content-Type","application/x-www-form-urlencoded")]
    return op

def form_fields(h):
    f = lambda n:(re.search(r'name="%s"[^>]*value="([^"]*)"'%n,h) or [None,None])[1]
    return f("SYNCHRONIZER_TOKEN"), f("SYNCHRONIZER_URI"), f("method"), f("firDate")

def parse_rows(h):
    rows=[]
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>',h,re.S):
        cells=[re.sub(r'<[^>]+>','',c).replace('&nbsp;','').strip()
               for c in re.findall(r'<td[^>]*>(.*?)</td>',tr,re.S)]
        if len(cells)>=5 and re.match(r'^\d+$',cells[0]):
            n=int(cells[0])
            if 1<=n<=15:
                rows.append([n,int(cells[2].replace(',','')),
                             int(cells[3].replace(',','')),float(cells[4].replace(',',''))])
    return rows if len(rows)==15 else None

def stock_name(h):
    m=re.search(r'證券名稱[：:]\s*([^\s<：:]+)',h)
    return m.group(1) if m else ""

def finmind(stock, start, end):
    url=("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice"
         "&data_id=%s&start_date=%s&end_date=%s"%(stock,start,end))
    return json.load(urllib.request.urlopen(url,timeout=60)).get("data",[])

def fetch_price_aligned(stock,dates):
    try:
        s=dates[0][:4]+"-"+dates[0][4:6]+"-"+dates[0][6:8]
        e=dates[-1][:4]+"-"+dates[-1][4:6]+"-"+dates[-1][6:8]
        pdays=[(d["date"].replace("-",""),d["close"]) for d in finmind(stock,s,e)]
        if not pdays: return None
        out=[]
        for d in dates:
            pick=None
            for k,c in pdays:
                if k<=d: pick=c
                else: break
            out.append(pick)
        return out if any(x is not None for x in out) else None
    except Exception:
        return None

_LC={}
def latest_close(stock):
    e=_LC.get(stock)
    if e and time.time()-e[2]<600: return e[0],e[1]
    try:
        end=datetime.now().strftime("%Y-%m-%d")
        start=(datetime.now()-timedelta(days=21)).strftime("%Y-%m-%d")
        data=finmind(stock,start,end)
        if data:
            last=data[-1]; _LC[stock]=(last["close"],last["date"],time.time())
            return last["close"],last["date"]
    except Exception: pass
    return None,None

def scrape(stock):
    op=make_opener()
    h=op.open(BASE,timeout=30).read().decode("utf-8","replace")
    st=list(form_fields(h))
    dates=re.findall(r'<option[^>]*value="(\d{8})"',h)
    if not dates: raise RuntimeError("無法取得日期清單")
    out,name={},""
    for d in sorted(dates):
        body=urllib.parse.urlencode({"SYNCHRONIZER_TOKEN":st[0],"SYNCHRONIZER_URI":st[1],
            "method":st[2],"firDate":st[3],"scaDate":d,"sqlMethod":"StockNo",
            "stockNo":stock,"stockName":""}).encode()
        try:
            r=op.open(urllib.request.Request(BASE,data=body),timeout=30).read().decode("utf-8","replace")
        except Exception:
            continue
        nt=form_fields(r)
        if nt[0]: st=list(nt)
        rows=parse_rows(r)
        if rows:
            out[d]=rows
            if not name: name=stock_name(r)
        time.sleep(0.08)
    if not out: raise RuntimeError("查無資料(代號可能有誤)")
    dts=sorted(out)
    labels=[d[:4]+"/"+d[4:6]+"/"+d[6:8] for d in dts]
    pct=[[out[d][t][3] for t in range(15)] for d in dts]
    ppl=[[out[d][t][1] for t in range(15)] for d in dts]
    px=fetch_price_aligned(stock,dts)
    return {"stock":stock,"name":name,"labels":labels,"LBL":LBL,"PCT":pct,"PPL":ppl,"PX":px}

_NW={"v":None,"t":0.0}
def newest_week():
    if time.time()-_NW["t"]<1800 and _NW["v"]: return _NW["v"]
    try:
        op=make_opener()
        h=op.open(BASE,timeout=30).read().decode("utf-8","replace")
        ds=re.findall(r'value="(\d{8})"',h)
        _NW["v"]=max(ds) if ds else None; _NW["t"]=time.time()
    except Exception: pass
    return _NW["v"]

def cached_name(stock):
    fp=os.path.join(CACHE,"%s.json"%stock)
    if os.path.exists(fp):
        try: return json.load(open(fp,encoding="utf-8")).get("name","")
        except Exception: pass
    return ""

def get_payload(stock, force):
    fp=os.path.join(CACHE,"%s.json"%stock)
    cached=None
    if os.path.exists(fp):
        try: cached=json.load(open(fp,encoding="utf-8"))
        except Exception: cached=None
    if cached is not None and not force:
        nw=newest_week()
        clast=cached["labels"][-1].replace("/","")
        if (nw is None) or (clast>=nw):
            cached["_status"]="快取（已是最新 "+cached["labels"][-1]+"）"
            return cached
        print("  發現新週 %s，自動更新 %s ..."%(nw,stock))
    else:
        print("  抓取 %s ..."%stock)
    p=scrape(stock)
    json.dump(p,open(fp,"w",encoding="utf-8"),ensure_ascii=False)
    gh_push_file(fp)
    p["_status"]="已更新到 "+p["labels"][-1]
    return p

def list_saved():
    arr=[]
    for fn in os.listdir(CACHE):
        if fn.endswith(".json"):
            try:
                p=json.load(open(os.path.join(CACHE,fn),encoding="utf-8"))
                arr.append({"stock":p["stock"],"name":p.get("name",""),"last":p["labels"][-1]})
            except Exception: pass
    arr.sort(key=lambda o:o["stock"])
    return {"newest": newest_week(), "items": arr}

# ---- 我的最愛 ----
def load_fav():
    try: f=json.load(open(FAVFILE,encoding="utf-8"))
    except Exception: f={}
    f.setdefault("active",{}); f.setdefault("closed",[]); return f
def save_fav(f):
    json.dump(f,open(FAVFILE,"w",encoding="utf-8"),ensure_ascii=False)
    gh_push_file(FAVFILE)
def fav_add(stock):
    f=load_fav()
    if stock in f["active"]: return
    px,dt=latest_close(stock)
    f["active"][stock]={"stock":stock,"name":cached_name(stock),
        "add_date":datetime.now().strftime("%Y-%m-%d %H:%M"),"add_price":px,"add_close_date":dt}
    save_fav(f)
def fav_remove(stock):
    f=load_fav()
    a=f["active"].pop(stock,None)
    if a:
        px,dt=latest_close(stock)
        ret=round((px/a["add_price"]-1)*100,2) if (a.get("add_price") and px) else None
        a.update({"remove_date":datetime.now().strftime("%Y-%m-%d %H:%M"),
                  "remove_price":px,"remove_close_date":dt,"ret":ret})
        f["closed"].insert(0,a); save_fav(f)
def fav_view():
    f=load_fav(); act=[]
    for s,a in f["active"].items():
        px,dt=latest_close(s)
        ret=round((px/a["add_price"]-1)*100,2) if (a.get("add_price") and px) else None
        b=dict(a); b["cur_price"]=px; b["cur_date"]=dt; b["ret"]=ret; act.append(b)
    act.sort(key=lambda o:o["stock"])
    return {"active":act,"closed":f["closed"]}

# ---- 借貸趨勢:TWSE「借貸款項擔保品餘額表」證券商不限用途款項借貸 每日趨勢 ----
LEND_URL   = "https://www.twse.com.tw/rwd/zh/marginTrading/TWTA1U"
LEND_CACHE = os.path.join(DATA_DIR, "lending_cache")
os.makedirs(LEND_CACHE, exist_ok=True)
LEND_START = os.environ.get("LEND_START") or (datetime.now()-timedelta(days=120)).strftime("%Y%m%d")  # 預設回溯~4個月,避免一次抓太多天被證交所擋
LEND_COLS  = {"prev":15, "buy":16, "sell":17, "repay":18, "change":19, "balance":20, "limit":21}
LEND_SLEEP = float(os.environ.get("LEND_SLEEP", "1.5"))   # 每抓一天間隔秒數,放慢速度避免觸發對方安全防護
LEND_MAXFAIL = 5   # 連續失敗(很可能是被暫時封鎖)就中止,避免越擋越嚴重
_LEND_LOCK = threading.Lock()
_LEND_PROG = {"building": False, "done": 0, "total": 0, "cur": "", "blocked": False}

def _lend_num(s):
    s=(s or "").replace(",","").strip()
    return int(s) if re.match(r'^-?\d+$',s) else 0

def lend_fetch_day(d):
    url=LEND_URL+"?response=json&date="+d
    req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"})
    with urllib.request.urlopen(req,timeout=30) as r:
        j=json.loads(r.read().decode("utf-8","replace"))
    if j.get("stat")!="OK" or not j.get("data"):
        return {"date":d,"holiday":True}
    tot={k:0 for k in LEND_COLS}
    for row in j["data"]:
        for k,i in LEND_COLS.items():
            if i<len(row): tot[k]+=_lend_num(row[i])
    tot["date"]=d; tot["n"]=len(j["data"])
    return tot

def lend_cache_path(d): return os.path.join(LEND_CACHE,d+".json")

def lend_get_day(d,force=False):
    fp=lend_cache_path(d)
    if not force and os.path.exists(fp):
        try: return json.load(open(fp,encoding="utf-8"))
        except Exception: pass
    tot=lend_fetch_day(d)
    json.dump(tot,open(fp,"w",encoding="utf-8"),ensure_ascii=False)
    gh_push_file(fp)
    return tot

def lend_trading_days(start,end):
    d=datetime.strptime(start,"%Y%m%d"); e=datetime.strptime(end,"%Y%m%d")
    out=[]
    while d<=e:
        if d.weekday()<5: out.append(d.strftime("%Y%m%d"))
        d+=timedelta(days=1)
    return out

def lend_series():
    arr=[]
    if os.path.isdir(LEND_CACHE):
        for fn in os.listdir(LEND_CACHE):
            if not fn.endswith(".json"): continue
            try:
                o=json.load(open(os.path.join(LEND_CACHE,fn),encoding="utf-8"))
                if not o.get("holiday"): arr.append(o)
            except Exception: pass
    arr.sort(key=lambda o:o["date"])
    return arr

def lend_build(start=None,end=None):
    with _LEND_LOCK:
        if _LEND_PROG["building"]: return
        _LEND_PROG["building"]=True
    _LEND_PROG["blocked"]=False
    try:
        start=start or LEND_START
        end=end or datetime.now().strftime("%Y%m%d")
        days=lend_trading_days(start,end)
        todo=[d for d in days if not os.path.exists(lend_cache_path(d))]
        _LEND_PROG["total"]=len(days); _LEND_PROG["done"]=len(days)-len(todo)
        nfail=0
        for d in todo:
            _LEND_PROG["cur"]=d
            try:
                lend_get_day(d); nfail=0
            except Exception as e:
                nfail+=1
                print("  [借貸趨勢] %s 失敗(%d):%s"%(d,nfail,e))
                if nfail>=LEND_MAXFAIL:
                    print("  [借貸趨勢] 連續失敗過多,可能被證交所暫時封鎖,停止本次建立")
                    _LEND_PROG["blocked"]=True
                    break
            _LEND_PROG["done"]+=1
            time.sleep(LEND_SLEEP)
    finally:
        _LEND_PROG["building"]=False; _LEND_PROG["cur"]=""

def lend_start_build_async(start=None,end=None):
    if _LEND_PROG["building"]: return
    threading.Thread(target=lend_build,args=(start,end),daemon=True).start()

class H(http.server.BaseHTTPRequestHandler):
    def _send(self,code,ctype,body):
        self.send_response(code); self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(len(body))); self.end_headers()
        self.wfile.write(body)
    def _json(self,o): self._send(200,"application/json; charset=utf-8",json.dumps(o,ensure_ascii=False).encode("utf-8"))
    def check_auth(self):
        if not AUTH: return True
        hdr=self.headers.get("Authorization","")
        if hdr.startswith("Basic "):
            try:
                dec=base64.b64decode(hdr[6:]).decode("utf-8","replace")
                pw=dec.split(":",1)[1] if ":" in dec else dec
                if pw==AUTH: return True
            except Exception: pass
        self.send_response(401); self.send_header("WWW-Authenticate",'Basic realm="chips"')
        self.send_header("Content-Length","0"); self.end_headers(); return False
    def do_GET(self):
        if not self.check_auth(): return
        u=urllib.parse.urlparse(self.path); q=urllib.parse.parse_qs(u.query)
        sk=(q.get("stock",[""])[0]).strip()
        if u.path in ("/","/index.html"):
            self._send(200,"text/html; charset=utf-8",APP_HTML.encode("utf-8")); return
        if u.path=="/lending":
            self._send(200,"text/html; charset=utf-8",LEND_HTML.encode("utf-8")); return
        if u.path=="/api/lending":
            s=(q.get("start",[""])[0]).strip() or None
            e=(q.get("end",[""])[0]).strip() or None
            lend_start_build_async(s,e)
            self._json({"series":lend_series(),"progress":_LEND_PROG,"start":LEND_START}); return
        if u.path=="/api/saved": self._json(list_saved()); return
        if u.path=="/api/fav": self._json(fav_view()); return
        if u.path=="/api/fav/add":
            if re.match(r'^\w{3,6}$',sk): fav_add(sk)
            self._json(fav_view()); return
        if u.path=="/api/fav/remove":
            fav_remove(sk); self._json(fav_view()); return
        if u.path=="/api/chips":
            if not re.match(r'^\w{3,6}$',sk): self._json({"error":"代號格式錯誤"}); return
            try: self._json(get_payload(sk,"force" in q))
            except Exception as e: self._json({"error":str(e)})
            return
        self._send(404,"text/plain; charset=utf-8","not found".encode())
    def log_message(self,*a): pass

APP_HTML = r"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>集保籌碼瀏覽器</title>
<style>
:root{--fg:#1c1c1c;--mut:#6b6b6b;--line:#e3e3e3;--card:#fff;--bg:#f6f6f4;--accent:#0F6E56}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,"Segoe UI","Noto Sans TC",Arial,sans-serif;line-height:1.6}
.wrap{max-width:1080px;margin:0 auto;padding:22px 18px 60px}
h1{font-size:22px;font-weight:600;margin:0 0 2px}
h2{font-size:17px;font-weight:600;margin:28px 0 8px}
.sub{color:var(--mut);font-size:13px;margin-bottom:6px}
#meta{font-size:18px;font-weight:600;color:#fff;background:var(--accent);display:inline-block;padding:4px 14px;border-radius:8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-top:10px}
input,select,button{font:inherit;padding:6px 12px;border:1px solid #c9c9c9;border-radius:8px;background:#fff;cursor:pointer}
input{cursor:text}
button:hover{background:#f0f0ee}
button.on{background:#e7f1ee;border-color:var(--accent);font-weight:600}
button:disabled{opacity:.5;cursor:default}
.starbtn{border-color:#caa53a;background:#fdf7e6}
label{font-size:13px;color:var(--mut)}
.ctl{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.barrow{display:grid;grid-template-columns:130px 1fr 56px;align-items:center;gap:8px;margin:3px 0;font-size:12px}
.track{background:#f0f0ee;border-radius:4px;height:18px;overflow:hidden}
.bar{height:100%;background:var(--accent);border-radius:4px}
.bar.big{background:#0a4a3a}
.val{text-align:right;font-variant-numeric:tabular-nums;color:#333}
.tlbl{text-align:right;color:#555;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hmwrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
.hml{position:sticky;left:0;background:var(--card);z-index:2;box-shadow:0 0 0 1px var(--card)}
.mobonly{display:none}
.legend{display:flex;gap:8px;align-items:center;font-size:12px;color:var(--mut);margin:8px 0}
.sw{display:inline-block;width:44px;height:12px;border-radius:2px}
.kv{display:flex;gap:18px;flex-wrap:wrap;font-size:13px;color:#333;margin-top:8px}
.kv b{color:var(--accent)}
#saved button{padding:4px 10px;margin:0 6px 6px 0;font-size:13px}
.favscroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
table.fav{border-collapse:collapse;min-width:520px;font-size:13px;margin-top:6px}
table.fav th,table.fav td{border-bottom:1px solid #eee;padding:5px 8px;text-align:right;white-space:nowrap}
table.fav th:first-child,table.fav td:first-child{text-align:left}
.up{color:#c0392b;font-weight:600}.down{color:#0F6E56;font-weight:600}
a.favlink{color:var(--accent);text-decoration:none}
details{margin-top:8px}
@media(max-width:600px){
  .wrap{padding:12px 10px 50px}
  h1{font-size:18px}
  h2{font-size:15px;margin:20px 0 6px}
  .card{padding:10px 12px}
  .barrow{grid-template-columns:106px 1fr 46px;font-size:11px;gap:5px}
  .mobonly{display:inline}
  #meta{font-size:14px;padding:3px 10px}
  .ctl{gap:7px}
  input,select,button{padding:7px 10px;font-size:14px}
  #saved button{font-size:12px}
  .sub{font-size:12px}
  .kv{font-size:12px;gap:10px}
  label{font-size:12px}
}
</style></head><body><div class="wrap">
<h1>集保籌碼瀏覽器</h1>
<div class="sub">輸入代號即時產生:z-score 熱力圖 + 各級距占比 + 焦點疊股價。點熱力圖任一格,下方兩張圖會跳到該週、該級距。　<a href="/lending" style="color:var(--accent)">→ 不限用途借貸每日趨勢圖</a></div>
<div class="card">
  <div class="ctl">
    <input id="code" placeholder="代號 例 6291（可連續輸入排隊）" style="width:210px">
    <button id="go">查詢 / 加入待查</button>
    <label><input type="checkbox" id="fc"> 強制重新抓取</label>
    <span id="status" style="margin-left:4px;font-size:13px;color:#555"></span>
  </div>
  <div id="queue" style="margin:2px 0 4px"></div>
  <div><span style="font-size:13px;color:#6b6b6b">已查過:</span> <span id="saved"></span> <button id="refall" style="display:none"></button></div>
</div>

<div class="card">
  <div style="font-weight:600">★ 我的最愛 — 加入時點報酬追蹤</div>
  <div id="favbox"><span style="color:#999;font-size:13px">尚無,查一檔後按「加入最愛」</span></div>
  <details><summary style="font-size:13px;color:#6b6b6b;cursor:pointer">歷史紀錄(已移除的最愛)</summary><div id="closedbox"></div></details>
</div>

<div id="app" style="display:none">
<div style="display:flex;align-items:center;gap:12px;margin-top:16px;flex-wrap:wrap">
  <span id="meta"></span><button id="star" class="starbtn" style="display:none"></button>
</div>
<div class="kv" id="kv"></div>

<h2>① 逐級 z-score 熱力圖</h2>
<div class="sub">每列以自身歷史標準化:橫向色帶=真實遷移,零星斑點=雜訊。<b>點任一格</b>:②分布圖跳到該週、③焦點圖跳到該級距(綠框=所選格,綠線=所選列,橘框=所選週)。<b class="mobonly">圖表可左右滑動,級距標籤會固定在左側。</b></div>
<div class="card">
  <div class="ctl">
    <button id="mp" class="on">占比% z-score</button>
    <button id="mn">人數 z-score</button>
    <label id="pxlbl" style="margin-left:6px"><input type="checkbox" id="pxck"> 疊加股價(對數)</label>
    <div class="legend" style="margin-left:auto">
      <span class="sw" style="background:#185FA5"></span>低 <span class="sw" style="background:#e9e9e9"></span>平 <span class="sw" style="background:#D85A30"></span>高
    </div>
  </div>
  <div class="hmwrap"><div id="pxstrip"></div><div id="hm"></div></div>
</div>

<h2>② 各級距占集保比例(乾淨版)</h2>
<div class="card">
  <div class="ctl"><label>資料日期</label><select id="wk"></select>
  <label style="margin-left:8px"><input type="checkbox" id="ex"> 排除 1,000,001以上(看清小級距)</label></div>
  <div id="bars"></div>
</div>

<h2>③ 焦點級距 vs 股價</h2>
<div class="sub">綠線=所選級距 z-score(隨①占比/人數切換);灰線=股價(對數)。看綠線轉折是否領先灰線。</div>
<div class="card"><div class="hmwrap"><div id="focus"></div></div></div>
</div>
</div>
<script>
let P=null,CURM='pct',SELT=10,SELW=0,W=0,CW=11,CH=19,X0=120,FAVSET=new Set();
let QUEUE=[],BUSY=false;
const isMob=()=>window.innerWidth<600;
function calcDims(){
  const mob=isMob();X0=mob?104:120;CH=mob?24:19;
  const wrap=el('hm')?el('hm').parentElement:null;
  const avail=(wrap?wrap.clientWidth:window.innerWidth)-(mob?2:32);
  const fit=Math.floor((avail-X0)/Math.max(W,1));
  CW=mob?Math.max(12,Math.min(16,fit)):Math.max(5,Math.min(13,fit));
}

const el=id=>document.getElementById(id);
function displayPayload(j){
  P=j;CURM='pct';
  el('app').style.display='block';
  el('status').textContent='✓ '+P.stock+' '+(P.name||'')+(P._status?'　'+P._status:'');
  renderAll();
}
async function loadStock(code,force){
  code=(code||'').trim(); if(!code) return;
  el('status').textContent='讀取 '+code+' …';
  try{
    const r=await fetch('/api/chips?stock='+encodeURIComponent(code)+(force?'&force=1':''));
    const j=await r.json();
    if(j.error){el('status').textContent='✗ '+code+'：'+j.error;return;}
    displayPayload(j); loadSaved();
  }catch(e){el('status').textContent='✗ 連線錯誤：'+e;}
}
// ---- 待查佇列：邊查邊排隊，逐檔依序抓取（不並行）----
function renderQueue(){
  const box=el('queue'); if(!box) return;
  if(!QUEUE.length){box.innerHTML='';return;}
  let h='<span style="font-size:13px;color:#6b6b6b">待查佇列：</span> ';
  QUEUE.forEach(q=>{
    const ic=q.status==='run'?'⟳':q.status==='done'?'✓':q.status==='err'?'✗':'⏳';
    const cl=q.status==='run'?'color:#D85A30;font-weight:600':q.status==='done'?'color:#0F6E56':q.status==='err'?'color:#c0392b':'color:#888';
    const tip=q.status==='run'?'抓取中…約40秒':q.status==='done'?'完成，點看圖':q.status==='err'?'失敗':'排隊中';
    h+='<button data-q="'+q.code+'" title="'+tip+'" style="padding:3px 9px;margin:0 5px 5px 0;font-size:13px;'+cl+'">'+ic+' '+q.code+'</button>';
  });
  if(QUEUE.some(q=>q.status==='done'||q.status==='err'))
    h+='<button id="qclear" style="padding:3px 9px;font-size:12px;color:#888">清掉已完成</button>';
  box.innerHTML=h;
  box.querySelectorAll('[data-q]').forEach(e=>e.onclick=()=>{const q=QUEUE.find(x=>x.code===e.dataset.q);if(q&&q.status==='done')loadStock(q.code,false);});
  const qc=el('qclear'); if(qc) qc.onclick=()=>{QUEUE=QUEUE.filter(q=>q.status==='wait'||q.status==='run');renderQueue();};
}
function enqueue(code){
  code=(code||'').trim(); if(!code) return;
  if(!/^\w{3,6}$/.test(code)){el('status').textContent='✗ 代號格式錯誤：'+code;return;}
  if(QUEUE.some(q=>q.code===code&&(q.status==='wait'||q.status==='run'))){el('status').textContent='「'+code+'」已在待查佇列';el('code').value='';return;}
  QUEUE=QUEUE.filter(q=>!(q.code===code&&(q.status==='done'||q.status==='err')));
  QUEUE.push({code:code,status:'wait',force:el('fc').checked});
  el('code').value=''; renderQueue(); pump();
}
async function pump(){
  if(BUSY) return;
  const item=QUEUE.find(q=>q.status==='wait'); if(!item) return;
  BUSY=true; item.status='run'; renderQueue();
  const waiting=QUEUE.filter(q=>q.status==='wait').length;
  el('status').textContent='抓取 '+item.code+' 中…（約40秒'+(waiting?'，後面還排 '+waiting+' 檔':'')+'）';
  try{
    const r=await fetch('/api/chips?stock='+encodeURIComponent(item.code)+(item.force?'&force=1':''));
    const j=await r.json();
    if(j.error){item.status='err';el('status').textContent='✗ '+item.code+'：'+j.error;}
    else{item.status='done';
      if(!P) displayPayload(j);
      else el('status').textContent='✓ '+item.code+' '+(j.name||'')+' 完成'+(QUEUE.some(q=>q.status==='wait')?'，接著下一檔…':'（全部完成）');
      loadSaved(); loadFav();
    }
  }catch(e){item.status='err';el('status').textContent='✗ '+item.code+'：連線錯誤';}
  renderQueue(); BUSY=false; pump();
}
async function loadSaved(){
  try{const r=await fetch('/api/saved');const j=await r.json();
    const items=j.items||[],newest=j.newest;
    if(!items.length){el('saved').innerHTML='<span style="color:#999;font-size:13px">尚無</span>';el('refall').style.display='none';return;}
    el('saved').innerHTML='';const stale=[];
    items.forEach(o=>{const sl=newest&&o.last.split('/').join('')<newest;if(sl)stale.push(o.stock);
      const b=document.createElement('button');b.innerHTML=(sl?'<span style="color:#D85A30">●</span> ':'')+o.stock+' '+(o.name||'');
      b.title=o.last+(sl?'（可更新到 '+newest.slice(0,4)+'/'+newest.slice(4,6)+'/'+newest.slice(6)+'）':'（已最新）');
      b.onclick=()=>loadStock(o.stock,false);el('saved').appendChild(b);});
    const ra=el('refall');ra.dataset.stale=JSON.stringify(stale);
    ra.style.display=stale.length?'':'none';ra.textContent='⟳ 一鍵更新過舊（'+stale.length+'）';
  }catch(e){}
}
function pctSpan(v){if(v==null)return '<span style="color:#999">—</span>';return '<span class="'+(v>=0?'up':'down')+'">'+(v>=0?'+':'')+v.toFixed(2)+'%</span>';}
async function loadFav(){
  try{const r=await fetch('/api/fav');const j=await r.json();
    FAVSET=new Set((j.active||[]).map(o=>o.stock));
    const a=j.active||[];
    if(!a.length){el('favbox').innerHTML='<span style="color:#999;font-size:13px">尚無,查一檔後按「加入最愛」</span>';}
    else{let h='<div class="favscroll"><table class="fav"><tr><th>標的</th><th>加入日</th><th>加入價</th><th>現價</th><th>報酬</th><th></th></tr>';
      a.forEach(o=>{h+='<tr><td><a href="#" class="favlink" data-s="'+o.stock+'">'+o.stock+' '+(o.name||'')+'</a></td><td>'+(o.add_date||'').slice(0,10)+'</td><td>'+(o.add_price!=null?o.add_price:'—')+'</td><td>'+(o.cur_price!=null?o.cur_price:'—')+'</td><td>'+pctSpan(o.ret)+'</td><td><button data-rm="'+o.stock+'" style="padding:2px 8px;font-size:12px">移除</button></td></tr>';});
      h+='</table></div>';el('favbox').innerHTML=h;
      el('favbox').querySelectorAll('.favlink').forEach(e=>e.onclick=ev=>{ev.preventDefault();loadStock(e.dataset.s,false);});
      el('favbox').querySelectorAll('[data-rm]').forEach(e=>e.onclick=async()=>{e.disabled=true;await fetch('/api/fav/remove?stock='+encodeURIComponent(e.dataset.rm));loadFav();});}
    const c=j.closed||[];
    if(!c.length){el('closedbox').innerHTML='<span style="color:#999;font-size:13px">(無)</span>';}
    else{let h='<table class="fav"><tr><th>標的</th><th>加入→移除</th><th>加入價</th><th>移除價</th><th>報酬</th></tr>';
      c.forEach(o=>{h+='<tr><td>'+o.stock+' '+(o.name||'')+'</td><td>'+(o.add_date||'').slice(0,10)+' → '+(o.remove_date||'').slice(0,10)+'</td><td>'+(o.add_price!=null?o.add_price:'—')+'</td><td>'+(o.remove_price!=null?o.remove_price:'—')+'</td><td>'+pctSpan(o.ret)+'</td></tr>';});
      h+='</table>';el('closedbox').innerHTML=h;}
    updateStar();
  }catch(e){}
}
function updateStar(){const b=el('star');if(!P){b.style.display='none';return;}b.style.display='';b.textContent=FAVSET.has(P.stock)?'★ 移除最愛':'☆ 加入最愛';}
function renderAll(){
  W=P.labels.length; calcDims();
  SELW=W-1; if(SELT>14)SELT=10;
  el('meta').textContent=P.stock+' '+(P.name||'')+'　'+P.labels[0]+' ~ '+P.labels[W-1]+'　共 '+W+' 週';
  const f=P.PCT[W-1],g=(a,b)=>f.slice(a,b).reduce((x,y)=>x+y,0);
  el('kv').innerHTML='最新('+P.labels[W-1]+'):  散戶(≤1萬股) <b>'+g(0,3).toFixed(2)+'%</b>  中實戶 <b>'+g(3,11).toFixed(2)+'%</b>  大戶(≥400張) <b>'+g(11,15).toFixed(2)+'%</b>  千張大戶 <b>'+f[14].toFixed(2)+'%</b>';
  const wk=el('wk');wk.innerHTML='';
  P.labels.forEach((d,i)=>{const o=document.createElement('option');o.value=i;o.textContent=d;wk.appendChild(o);});
  wk.value=SELW;
  el('pxlbl').style.display=P.PX?'':'none';
  setMode('pct'); updateStar();
  requestAnimationFrame(()=>{[el('hm'),el('focus')].forEach(n=>{const w=n.parentElement;w.scrollLeft=w.scrollWidth;});});
}
function drawBars(){
  const i=SELW,v=P.PCT[i],excl=el('ex').checked;
  const idx=excl?[...Array(14).keys()]:[...Array(15).keys()];
  const mx=Math.max(...idx.map(k=>v[k]),0.001);
  let h='<div style="font-size:12px;color:#6b6b6b;margin-bottom:6px">所選週:<b style="color:#0F6E56">'+P.labels[i]+'</b></div>';
  for(const k of idx){const w=(v[k]/mx*100).toFixed(1);const hl=(k===SELT);
    h+='<div class="barrow"><div class="tlbl" style="'+(hl?'color:#0F6E56;font-weight:600':'')+'" title="'+P.LBL[k]+'">'+(hl?'▸ ':'')+P.LBL[k]+'</div><div class="track"><div class="bar'+(k===14?' big':'')+'" style="width:'+w+'%"></div></div><div class="val">'+v[k].toFixed(2)+'%</div></div>';}
  el('bars').innerHTML=h;
}
function zmat(M){const z=[];for(let t=0;t<15;t++){const c=M.map(r=>r[t]);const mu=c.reduce((a,b)=>a+b,0)/W;
  const sd=Math.sqrt(c.reduce((a,b)=>a+(b-mu)**2,0)/W)||1e-9;z.push(c.map(x=>(x-mu)/sd));}return z;}
function col(z){const a=Math.min(Math.abs(z)/2.2,1);if(Math.abs(z)<1e-6)return'#ededed';
  return z>0?'rgba(216,90,48,'+(a*0.9).toFixed(2)+')':'rgba(24,95,165,'+(a*0.9).toFixed(2)+')';}
function drawHM(){
  const M=CURM==='pct'?P.PCT:P.PPL,z=zmat(M);
  const mob=isMob();
  const row='display:flex;gap:1px;align-items:center;width:max-content;margin-bottom:1px;';
  const lblc='flex:0 0 '+X0+'px;padding-right:6px;cursor:pointer;height:'+CH+'px;line-height:'+CH+'px;';
  let h='<div style="font-size:'+(mob?10:11)+'px">';
  for(let t=0;t<15;t++){const selRow=(t===SELT);
    h+='<div style="'+row+'"><div class="tlbl hml" data-t="'+t+'" style="'+lblc+(selRow?'color:#0F6E56;font-weight:600':'')+'">'+(selRow?'▸ ':'')+P.LBL[t]+'</div>';
    for(let w=0;w<W;w++){const raw=M[w][t];let stl='flex:0 0 '+CW+'px;height:'+CH+'px;border-radius:2px;cursor:pointer;background:'+col(z[t][w]);
      if(selRow&&w===SELW)stl+=';outline:2px solid #0F6E56;z-index:1';
      else if(selRow)stl+=';outline:1px solid #0F6E56';
      else if(w===SELW)stl+=';outline:1px solid #c9a36a';
      h+='<div data-t="'+t+'" data-w="'+w+'" title="'+P.LBL[t]+' '+P.labels[w]+' 值='+raw+(CURM==='pct'?'%':'人')+' z='+z[t][w].toFixed(2)+'" style="'+stl+'"></div>';}
    h+='</div>';
  }
  h+='<div style="'+row+'"><div class="hml" style="flex:0 0 '+X0+'px;height:44px"></div>';
  for(let w=0;w<W;w++){const lab=(w===SELW)?('<b style="color:#0F6E56">'+P.labels[w].slice(5)+'</b>'):(w%4===0?P.labels[w].slice(5):'');
    h+='<div style="flex:0 0 '+CW+'px;font-size:'+(mob?10:9)+'px;color:#aaa;writing-mode:vertical-rl;height:44px;overflow:hidden">'+lab+'</div>';}
  h+='</div></div>';
  const c=el('hm'),wr=c.parentElement,sl=wr.scrollLeft;c.innerHTML=h;wr.scrollLeft=sl;
  c.querySelectorAll('[data-t]').forEach(e=>{e.onclick=()=>{
    SELT=+e.dataset.t;
    if(e.dataset.w!==undefined){SELW=+e.dataset.w;el('wk').value=SELW;drawBars();}
    drawHM();drawFocus();
  };});
}
function priceLine(X,Yfn){
  if(!P.PX) return null;
  const pts=[];for(let i=0;i<W;i++){if(P.PX[i]!=null)pts.push([i,P.PX[i]]);}
  if(pts.length<2) return null;
  const lv=pts.map(p=>Math.log(p[1])),lo=Math.min(...lv),hi=Math.max(...lv),rng=(hi-lo)||1;
  let d='';pts.forEach((p,k)=>{d+=(k?'L':'M')+X(p[0]).toFixed(1)+' '+Yfn((Math.log(p[1])-lo)/rng).toFixed(1)+' ';});
  return {d:d,lo:Math.exp(lo),hi:Math.exp(hi)};
}
function fmtP(v){return v>=100?Math.round(v).toLocaleString():v.toFixed(1);}
function drawPrice(){
  const box=el('pxstrip'),wr=box.parentElement,sl=wr.scrollLeft;
  if(!P.PX||!el('pxck').checked){box.innerHTML='';wr.scrollLeft=sl;return;}
  const x0=X0,pitch=CW+1,w=x0+W*pitch,h=92,top=10,bot=18;
  const X=i=>x0+i*pitch+CW/2,Yfn=fr=>top+(h-top-bot)*(1-fr);
  const pl=priceLine(X,Yfn);if(!pl){box.innerHTML='';return;}
  let s='<svg width="'+w+'" height="'+h+'" style="display:block">';
  s+='<line x1="'+x0+'" y1="'+top+'" x2="'+w+'" y2="'+top+'" stroke="#eee"/><line x1="'+x0+'" y1="'+(h-bot)+'" x2="'+w+'" y2="'+(h-bot)+'" stroke="#eee"/>';
  const sx=X(SELW);s+='<line x1="'+sx+'" y1="'+top+'" x2="'+sx+'" y2="'+(h-bot)+'" stroke="#c9a36a"/>';
  s+='<path d="'+pl.d+'" fill="none" stroke="#111" stroke-width="1.6"/>';
  s+='<text x="'+(x0-6)+'" y="'+(top+4)+'" text-anchor="end" font-size="10" fill="#999">'+fmtP(pl.hi)+'</text>';
  s+='<text x="'+(x0-6)+'" y="'+(h-bot+4)+'" text-anchor="end" font-size="10" fill="#999">'+fmtP(pl.lo)+'</text>';
  s+='<text x="6" y="'+((top+h-bot)/2)+'" font-size="10" fill="#666">股價</text></svg>';
  box.innerHTML=s;wr.scrollLeft=sl;
}
function drawFocus(){
  const box=el('focus'),wr=box.parentElement,sl=wr.scrollLeft;
  const x0=X0,pitch=CW+1,w=x0+W*pitch,h=150,top=28,bot=24;
  const z=zmat(CURM==='pct'?P.PCT:P.PPL)[SELT];
  const zmax=Math.max(2.2,...z.map(v=>Math.abs(v)));
  const X=i=>x0+i*pitch+CW/2,Yz=v=>top+(h-top-bot)*(1-(v+zmax)/(2*zmax)),Yfn=fr=>top+(h-top-bot)*(1-fr);
  let s='<svg width="'+w+'" height="'+h+'" style="display:block">';
  s+='<line x1="'+x0+'" y1="'+Yz(0)+'" x2="'+w+'" y2="'+Yz(0)+'" stroke="#e2e2e2"/>';
  const sx=X(SELW);s+='<line x1="'+sx+'" y1="'+top+'" x2="'+sx+'" y2="'+(h-bot)+'" stroke="#c9a36a"/>';
  const pl=priceLine(X,Yfn);
  if(pl){s+='<path d="'+pl.d+'" fill="none" stroke="#bcbcbc" stroke-width="1.4"/>';
    s+='<text x="'+(w-2)+'" y="'+(top+10)+'" text-anchor="end" font-size="10" fill="#999">股價 '+fmtP(pl.hi)+'</text>';}
  let dz='';for(let i=0;i<W;i++){dz+=(i?'L':'M')+X(i).toFixed(1)+' '+Yz(z[i]).toFixed(1)+' ';}
  s+='<path d="'+dz+'" fill="none" stroke="#0F6E56" stroke-width="1.9"/>';
  for(let i=0;i<W;i++){s+='<circle cx="'+X(i).toFixed(1)+'" cy="'+Yz(z[i]).toFixed(1)+'" r="1.6" fill="'+(z[i]>=0?'#D85A30':'#185FA5')+'"/>';}
  if(isMob())s+='<text x="'+(w-2)+'" y="16" text-anchor="end" font-size="12" fill="#0F6E56">焦點:'+P.LBL[SELT]+'　'+(CURM==='pct'?'占比':'人數')+' z(綠)vs 股價(灰)</text>';
  else s+='<text x="'+x0+'" y="16" font-size="12" fill="#0F6E56">焦點:'+P.LBL[SELT]+'　'+(CURM==='pct'?'占比':'人數')+' z-score(綠)vs 股價(灰)</text>';
  s+='<text x="'+(x0-6)+'" y="'+(Yz(zmax)+4)+'" text-anchor="end" font-size="10" fill="#999">+'+zmax.toFixed(1)+'</text>';
  s+='<text x="'+(x0-6)+'" y="'+(Yz(0)+4)+'" text-anchor="end" font-size="10" fill="#bbb">0</text>';
  s+='<text x="'+(x0-6)+'" y="'+(Yz(-zmax)+4)+'" text-anchor="end" font-size="10" fill="#999">-'+zmax.toFixed(1)+'</text></svg>';
  box.innerHTML=s;wr.scrollLeft=sl;
}
function setMode(m){CURM=m;el('mp').classList.toggle('on',m==='pct');el('mn').classList.toggle('on',m==='ppl');drawHM();drawPrice();drawBars();drawFocus();}
el('go').onclick=()=>enqueue(el('code').value);
el('code').addEventListener('keydown',e=>{if(e.key==='Enter')enqueue(el('code').value);});
el('wk').onchange=()=>{SELW=+el('wk').value;drawBars();drawHM();drawPrice();drawFocus();};
el('ex').onchange=drawBars;
el('mp').onclick=()=>setMode('pct'); el('mn').onclick=()=>setMode('ppl');
el('pxck').onchange=drawPrice;
el('star').onclick=async()=>{if(!P)return;const inf=FAVSET.has(P.stock);el('star').disabled=true;
  try{await fetch('/api/fav/'+(inf?'remove':'add')+'?stock='+encodeURIComponent(P.stock));}catch(e){}
  el('star').disabled=false;loadFav();};
el('refall').onclick=()=>{
  const list=JSON.parse(el('refall').dataset.stale||'[]');if(!list.length)return;
  list.forEach(c=>enqueue(c));
};
loadSaved(); loadFav();
let _rt;window.addEventListener('resize',()=>{clearTimeout(_rt);_rt=setTimeout(()=>{if(P){calcDims();drawHM();drawPrice();drawFocus();}},200);});
</script></body></html>"""

LEND_HTML = r"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>不限用途借貸每日趨勢圖</title>
<style>
:root{--fg:#1c1c1c;--mut:#6b6b6b;--line:#e3e3e3;--card:#fff;--bg:#f6f6f4;--accent:#0F6E56}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font-family:-apple-system,"Segoe UI","Noto Sans TC",Arial,sans-serif;line-height:1.6}
.wrap{max-width:1080px;margin:0 auto;padding:22px 18px 60px}
h1{font-size:22px;font-weight:600;margin:0 0 2px}
.sub{color:var(--mut);font-size:13px;margin-bottom:6px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-top:10px}
input,button{font:inherit;padding:6px 12px;border:1px solid #c9c9c9;border-radius:8px;background:#fff;cursor:pointer}
input{cursor:text}
button:hover{background:#f0f0ee}
.ctl{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
label{font-size:13px;color:var(--mut)}
.kv{display:flex;gap:22px;flex-wrap:wrap;font-size:14px;color:#333;margin-top:6px}
.kv b{color:var(--accent);font-size:20px}
.up{color:#c0392b}.down{color:#0F6E56}
.hmwrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
a.back{color:var(--accent);text-decoration:none}
@media(max-width:600px){.wrap{padding:12px 10px 50px}h1{font-size:18px}.card{padding:10px 12px}}
</style></head><body><div class="wrap">
<h1>不限用途借貸每日趨勢圖</h1>
<div class="sub">資料來源:台灣證券交易所「借貸款項擔保品餘額表」(<a href="https://www.twse.com.tw/rwd/zh/marginTrading/TWTA1U?response=html" target="_blank">TWTA1U</a>) —「證券商不限用途款項借貸」欄位,逐日加總全市場今日餘額。　<a class="back" href="/">← 回集保籌碼瀏覽器</a></div>
<div class="card">
  <div class="ctl">
    <label>起始日 <input id="ds" type="date"></label>
    <label>結束日 <input id="de" type="date"></label>
    <button id="go">更新 / 建立歷史</button>
    <span id="status" style="font-size:13px;color:#555"></span>
  </div>
  <div class="kv" id="kv"></div>
</div>
<div class="card"><div class="hmwrap"><div id="chart"></div></div></div>
</div>
<script>
const el=id=>document.getElementById(id);
let S=[],TIMER=null;
function toISO(d){return d.slice(0,4)+'-'+d.slice(4,6)+'-'+d.slice(6,8);}
function toYMD(iso){return iso.replace(/-/g,'');}
function fmtNum(v){return Math.round(v).toLocaleString();}
async function poll(){
  const p=new URLSearchParams();
  if(el('ds').value) p.set('start',toYMD(el('ds').value));
  if(el('de').value) p.set('end',toYMD(el('de').value));
  const r=await fetch('/api/lending?'+p.toString());
  const j=await r.json();
  S=j.series||[];
  if(!el('ds').value && j.start) el('ds').value=toISO(j.start);
  drawKV(j.progress); drawChart();
  if(j.progress&&j.progress.building){
    el('status').textContent='建立中… '+j.progress.done+'/'+j.progress.total+'（處理到 '+(j.progress.cur?toISO(j.progress.cur):'')+'）';
    clearTimeout(TIMER); TIMER=setTimeout(poll,2000);
  }else if(j.progress&&j.progress.blocked){
    el('status').innerHTML='<span style="color:#c0392b">⚠ 疑似被證交所暫時封鎖(連續抓取失敗),已停止。請稍後(建議至少等 30~60 分鐘)再按「更新 / 建立歷史」，或縮小日期區間。</span>';
  }else{
    el('status').textContent=S.length?('共 '+S.length+' 個交易日'):'尚無資料';
  }
}
function drawKV(prog){
  if(!S.length){el('kv').innerHTML='';return;}
  const last=S[S.length-1],prev=S.length>1?S[S.length-2]:null;
  const diff=prev?last.balance-prev.balance:null;
  const pct=prev&&prev.balance?(diff/prev.balance*100):null;
  let h='<div>最新日期<br><b>'+toISO(last.date)+'</b></div>';
  h+='<div>今日餘額(仟股/張)<br><b>'+fmtNum(last.balance)+'</b></div>';
  if(diff!=null) h+='<div>較前一交易日<br><b class="'+(diff>=0?'up':'down')+'">'+(diff>=0?'+':'')+fmtNum(diff)+' ('+(pct>=0?'+':'')+pct.toFixed(2)+'%)</b></div>';
  el('kv').innerHTML=h;
}
function drawChart(){
  const box=el('chart');
  if(S.length<2){box.innerHTML='<div class="sub" style="padding:20px 0">資料不足，稍候或按「更新 / 建立歷史」</div>';return;}
  const pitch=Math.max(3,Math.min(10,Math.floor(900/S.length))),X0=90,top=16,bot=34,h=280;
  const w=X0+S.length*pitch+20;
  const vals=S.map(o=>o.balance),lo=Math.min(...vals),hi=Math.max(...vals),rng=(hi-lo)||1;
  const X=i=>X0+i*pitch,Y=v=>top+(h-top-bot)*(1-(v-lo)/rng);
  let d='';S.forEach((o,i)=>{d+=(i?'L':'M')+X(i).toFixed(1)+' '+Y(o.balance).toFixed(1)+' ';});
  let s='<svg width="'+w+'" height="'+h+'" style="display:block;font-family:inherit">';
  s+='<line x1="'+X0+'" y1="'+top+'" x2="'+w+'" y2="'+top+'" stroke="#eee"/><line x1="'+X0+'" y1="'+(h-bot)+'" x2="'+w+'" y2="'+(h-bot)+'" stroke="#ccc"/>';
  s+='<path d="'+d+'" fill="none" stroke="#0F6E56" stroke-width="1.8"/>';
  s+='<text x="'+(X0-8)+'" y="'+(top+4)+'" text-anchor="end" font-size="11" fill="#999">'+fmtNum(hi)+'</text>';
  s+='<text x="'+(X0-8)+'" y="'+(h-bot+4)+'" text-anchor="end" font-size="11" fill="#999">'+fmtNum(lo)+'</text>';
  const minGap=42,labelIdx=[];let lastX=-Infinity;
  for(let i=0;i<S.length;i++){
    const x=X(i);
    if(i===S.length-1){
      while(labelIdx.length&&(x-X(labelIdx[labelIdx.length-1]))<minGap) labelIdx.pop();
      labelIdx.push(i); break;
    }
    if(x-lastX>=minGap){labelIdx.push(i);lastX=x;}
  }
  const labelSet=new Set(labelIdx);
  S.forEach((o,i)=>{
    if(labelSet.has(i)) s+='<text x="'+X(i).toFixed(1)+'" y="'+(h-bot+16)+'" text-anchor="middle" font-size="10" fill="#999">'+toISO(o.date).slice(5)+'</text>';
    s+='<circle cx="'+X(i).toFixed(1)+'" cy="'+Y(o.balance).toFixed(1)+'" r="1.6" fill="#0F6E56"><title>'+toISO(o.date)+' 餘額='+fmtNum(o.balance)+'</title></circle>';
  });
  s+='</svg>';
  box.innerHTML=s;
}
el('go').onclick=()=>{clearTimeout(TIMER);poll();};
poll();
</script></body></html>"""

def main():
    gh_pull_all()
    envport=os.environ.get("PORT")
    if envport:
        port=int(envport)
        httpd=http.server.ThreadingHTTPServer(("0.0.0.0",port),H)
        print("server on 0.0.0.0:%d (cloud mode, auth=%s)"%(port,"on" if AUTH else "OFF"))
        try: httpd.serve_forever()
        except KeyboardInterrupt: pass
        return
    port=8830; httpd=None
    for p in range(8830,8851):
        try:
            httpd=http.server.ThreadingHTTPServer(("127.0.0.1",p),H); port=p; break
        except OSError: continue
    if not httpd: raise SystemExit("找不到可用埠號")
    url="http://127.0.0.1:%d"%port
    print("="*48); print(" 集保籌碼瀏覽器已啟動  %s"%url)
    print(" (若沒自動開啟,手動貼上網址;關閉本視窗即停止)"); print("="*48)
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try: httpd.serve_forever()
    except KeyboardInterrupt: pass

if __name__=="__main__":
    main()
