"""0단계 시범 — 패널에서 대기 중인 bg 세션에 답을 넣을 수 있나, 대기 종류를 상태 파일로 가를 수 있나.
실제 bg 세션 1개 (haiku low, 권한 모드 default → 권한 승인 대기가 생기게). claude 실행: --bg 1 + attach 2 + stop·rm 2.
로그: 같은 폴더 pilot.log (상태 변화·attach 화면 글자)."""
import json, os, re, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, "<저장소>")
from session_dashboard.term import Pty, parse_launch   # 패널이 쓰는 그 코드

HERE = Path(__file__).resolve().parent
LOG = open(HERE / "pilot.log", "w", encoding="utf-8")
CWD = Path("<작업 공간>/tasks/pilot-answer-delivery"); CWD.mkdir(exist_ok=True)
CL = Path.home() / ".claude"
T0 = time.time()
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-B]|\x1b[=>]|\r")

def log(*a):
    s = f"[{time.time()-T0:6.1f}s] " + " ".join(str(x) for x in a)
    print(s, flush=True); LOG.write(s + "\n"); LOG.flush()

def snap(bid):
    st = {}
    try:
        d = json.load(open(CL / "jobs" / bid / "state.json"))
        st.update(state=d.get("state"), tempo=d.get("tempo"), detail=(d.get("detail") or "")[:80],
                  needs=d.get("needsInput") or d.get("pending") or d.get("waitingFor"))
        st["job_keys"] = sorted(d.keys())
    except Exception as e:
        st["job"] = f"없음 {type(e).__name__}"
    for f in (CL / "sessions").glob("*.json"):
        try: s = json.load(open(f))
        except Exception: continue
        if s.get("jobId") == bid or s.get("id") == bid:
            st.update(sess_status=s.get("status"), waitingFor=s.get("waitingFor"), sess_keys=sorted(s.keys()))
    return st

def watch(bid, secs, until=None):
    last = None
    end = time.time() + secs
    while time.time() < end:
        st = snap(bid)
        view = {k: v for k, v in st.items() if not k.endswith("_keys")}
        if view != last:
            log("상태", json.dumps(view, ensure_ascii=False)); last = view
        if until and until(st):
            return st
        time.sleep(1)
    return snap(bid)

def screen(p, secs):
    buf = b""; end = time.time() + secs
    while time.time() < end:
        b = p.read()
        if b: buf += b
        else: time.sleep(0.1)
    return ANSI.sub("", buf.decode("utf-8", "replace"))

env = dict(os.environ)
r = subprocess.run(["claude", "--bg", "-n", "pilot-answer", "--model", "haiku", "--effort", "low", "--permission-mode", "default",
                    "Bash 도구로 `touch stamp-pilot.txt` 를 실행해. 끝나면 '끝' 한 단어만 답해."],
                   cwd=CWD, capture_output=True, text=True, timeout=90)
bid = parse_launch(r.stdout + r.stderr)
log("띄움 rc", r.returncode, "id", bid, "| 출력", (r.stdout + r.stderr).strip()[:200].replace("\n", " / "))
if not bid:
    sys.exit(1)
st = watch(bid, 90, until=lambda s: s.get("state") == "blocked" or s.get("waitingFor"))
log("첫 대기 키", st.get("job_keys"), st.get("sess_keys"))

# 1) 권한 승인 대기 → attach 해서 Enter (기본 선택 = 허용) → 떼기
p = Pty(["claude", "attach", bid], str(CWD), env, 120, 40)
txt = screen(p, 8)
log("attach 화면(끝 1500자) >>>\n" + txt[-1500:] + "\n<<<")
p.write(b"\r"); txt2 = screen(p, 4)
log("Enter 뒤 화면(끝 800자) >>>\n" + txt2[-800:] + "\n<<<")
log("떼기 rc", p.close())
st = watch(bid, 60, until=lambda s: s.get("state") in ("idle", "done") or (s.get("sess_status") == "idle" and (CWD / "stamp-pilot.txt").exists()))
log("파일 생김?", (CWD / "stamp-pilot.txt").exists())

# 2) 턴 끝 대기 → attach 해서 새 지시 입력 → 바로 떼기 → 세션이 혼자 처리하나
time.sleep(2)
p = Pty(["claude", "attach", bid], str(CWD), env, 120, 40)
screen(p, 6)
p.write("이번엔 숫자 7 하나만 답해.".encode()); time.sleep(0.5); p.write(b"\r")
txt3 = screen(p, 2)
log("입력 뒤 화면(끝 600자) >>>\n" + txt3[-600:] + "\n<<<")
log("떼기 rc", p.close())
st = watch(bid, 60, until=lambda s: s.get("sess_status") == "idle" and s.get("state") != "working")
try:
    tp = json.load(open(CL / "jobs" / bid / "state.json")).get("linkScanPath")
    rows = [json.loads(l) for l in open(tp, encoding="utf-8") if l.strip()]
    tail = [(x.get("type"), str(x.get("message", {}).get("content"))[:120]) for x in rows if x.get("type") in ("user", "assistant")][-6:]
    log("대화 끝 6줄", json.dumps(tail, ensure_ascii=False))
except Exception as e:
    log("대화 기록 못 읽음", e)
for cmd in (["claude", "stop", bid], ["claude", "rm", bid]):
    rr = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    log(" ".join(cmd[:2]), "rc", rr.returncode, (rr.stdout + rr.stderr).strip()[:120])
