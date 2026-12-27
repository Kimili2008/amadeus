"""Curriculum tab (ui/curriculum.js, ui/curriculum_map.js): the map layout, the exercise formulas, link safety, page hygiene."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core.curriculum.schema import KINDS
from tests.test_ui84fix3 import node_only

UI = Path(__file__).resolve().parents[1] / "ui"
NEW = ("curriculum.js", "curriculum_map.js")


def _node(code: str) -> Any:
    head = f"const C=require({json.dumps(str(UI / NEW[0]))}),M=require({json.dumps(str(UI / NEW[1]))});"
    out = subprocess.run(["node", "-e", head + code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _topics(edges: dict[str, list[str]]) -> list[dict[str, Any]]:
    return [{"id": i, "title": f"Topic {i} with a fairly long title", "prereqs": p} for i, p in edges.items()]


GRAPH = _topics({"a": [], "b": ["a"], "c": ["b"], "d": ["c", "a"], "e": ["a"], "f": ["e", "b"], "g": ["d", "f"], "h": [], "i": ["h", "c"],
                 "alone": [], "k": ["a", "h"], "l": ["k", "g"], "m": ["l", "a"]})  # fmt: skip

LAYOUT = """
const L=M.layout(TOPICS,s=>s.length*7), N=[...L.pos].map(([id,p])=>({id,...p}));
console.log(JSON.stringify({nodes:N,edges:L.edges,paths:L.edges.map(e=>M.path(L.pos.get(e.from),L.pos.get(e.to),e.via,L.pos.get(e.from),L.pos.get(e.to)))}));
"""


def _points(path: str) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for kind, raw in re.findall(r"([MLC])([^MLC]*)", path):
        v = [float(x) for x in re.findall(r"-?[\d.]+", raw)]
        p = list(zip(v[::2], v[1::2], strict=True))
        if kind == "M":
            out += p
            continue
        a = out[-1]
        for k in range(1, 41):
            t = k / 40
            q = [a, *p]
            while len(q) > 1:
                q = [(x[0] + (y[0] - x[0]) * t, x[1] + (y[1] - x[1]) * t) for x, y in zip(q, q[1:], strict=False)]
            out.append(q[0])
    return out


@node_only
def test_map_reads_left_to_right_and_no_line_crosses_a_label() -> None:
    d = _node(LAYOUT.replace("TOPICS", json.dumps(GRAPH)))
    at = {n["id"]: n for n in d["nodes"]}
    assert len(at) == len(GRAPH) and len(d["edges"]) == sum(len(t["prereqs"]) for t in GRAPH)
    assert all(at[e["from"]]["x"] < at[e["to"]]["x"] for e in d["edges"])
    boxes = {i: (n["x"] - 58, n["y"] - 8, n["x"] + 58, n["y"] + n["below"]) for i, n in at.items()}
    for i, a in boxes.items():
        for j, b in boxes.items():
            assert i == j or a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (i, j)
    for e, path in zip(d["edges"], d["paths"], strict=True):
        for x, y in _points(path):
            for i, b in boxes.items():       # the label starts 15 below the dot's centre
                assert not (b[0] < x < b[2] and at[i]["y"] + 13 < y < b[3]), (e["from"], e["to"], i)


@node_only
def test_map_layout_is_stable_and_survives_bad_graphs() -> None:
    code = LAYOUT.replace("TOPICS", json.dumps(GRAPH))
    assert _node(code) == _node(code)
    bad = _topics({"a": ["b", "gone", "a"], "b": ["a"], "c": []})
    d = _node(LAYOUT.replace("TOPICS", json.dumps(bad)))
    assert len(d["nodes"]) == 3 and all(isinstance(n["x"], (int, float)) and isinstance(n["y"], (int, float)) for n in d["nodes"])


@node_only
def test_exercise_notation_becomes_tex_and_words_stay_words() -> None:
    texts = ["Prove that if M_n = S_n^2 - n, then M_n is a martingale.", "Compute E[X1 | S] with 10^6 runs.", "Use (q/p)^{S_n} for a walk.",
             "Call my_func on 3 files, at least 9 of 36.", "the rate e^{-r(T-t)} (where T_a is a time)", "x < <img src=x>"]  # fmt: skip
    got = _node(f"console.log(JSON.stringify({json.dumps(texts)}.map(C.mathParts)))")
    assert [p["tex"] for p in got[0] if isinstance(p, dict)] == ["M_n = S_n^2 - n", "M_n"]
    assert [p["src"] for p in got[1] if isinstance(p, dict)] == ["E[X1 | S]", "10^6"]
    assert [p["tex"] for p in got[2] if isinstance(p, dict)] == ["(q/p)^{S_n}"]
    assert got[3] == [texts[3]]
    assert [p["src"] for p in got[4] if isinstance(p, dict)] == ["e^{-r(T-t)}", "T_a"]
    for text, parts in zip(texts, got, strict=True):     # nothing is lost
        assert "".join(p if isinstance(p, str) else p["src"] for p in parts) == text


@node_only
def test_only_web_addresses_become_links() -> None:
    urls = ["https://a.org/x", "http://a.org", "javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "//a.org", "", None]
    got = _node(f"console.log(JSON.stringify({json.dumps(urls)}.map(C.safeUrl)))")
    assert [bool(u) for u in got] == [True, True] + [False] * 6


@node_only
def test_every_kind_has_its_own_icon_and_unknown_ones_are_websites() -> None:
    kinds = [*KINDS, "website", "", None, "constructor"]
    got = _node(f"console.log(JSON.stringify({json.dumps(kinds)}.map(C.kindOf)))")
    known, unknown = got[: len(KINDS)], got[len(KINDS) :]
    assert len({name for name, _ in known}) == len({d for _, d in known}) == len(KINDS) == 6
    assert all(re.fullmatch(r"[MmLlHhVvCcAaZz\d .-]+", d) for _, d in known)
    assert unknown == [known[KINDS.index("article")]] * 4


@node_only
def test_saved_collapsed_categories_survive_bad_storage() -> None:
    raw = ['["a","b"]', None, "", "{bad", "null", "7", '{"a":1}', '["a",3,null]']
    got = _node(f"console.log(JSON.stringify({json.dumps(raw)}.map(r=>[...C.shutFrom(r)])))")
    assert got == [["a", "b"], [], [], [], [], [], [], ["a"]]


# Just enough of a page for the list view. STORE is localStorage; `boot` is a page load.
PAGE = """
class N{constructor(t){Object.assign(this,{tag:t,kids:[],at:{},dataset:{},style:{},on:{},className:'',own:''})}
 get classList(){const n=this,has=c=>n.className.split(' ').includes(c);return{contains:has,add:c=>{if(!has(c))n.className+=' '+c},
  toggle(c,v){n.className=n.className.split(' ').filter(x=>x!==c).join(' ');if(v)n.className+=' '+c}}}
 set textContent(v){this.kids=[];this.own=String(v)} get textContent(){return this.own+this.kids.map(k=>k.textContent??k).join('')}
 append(...k){this.kids.push(...k)} prepend(...k){this.kids.unshift(...k)} appendChild(k){this.kids.push(k);return k} get children(){return this.kids} get firstChild(){return this.kids[0]}
 setAttribute(k,v){this.at[k]=String(v)} getAttribute(k){return this.at[k]} removeAttribute(k){delete this.at[k]} addEventListener(k,f){this.on[k]=f} click(){this.on.click({stopPropagation(){}})}
 contains(){return false} scrollIntoView(){} focus(){} remove(){} all(){return this.kids.flatMap(k=>k instanceof N?[k,...k.all()]:[])}
 querySelectorAll(q){const v=/^\\[data-v="(.*)"\\]$/.exec(q);return this.all().filter(n=>v?n.dataset.v===v[1]:n.classList.contains(q.slice(1)))}
 querySelector(q){return this.querySelectorAll(q)[0]||null}}
let STORE={},broken=false,mapPick,keys=[],modal=null;
global.ResizeObserver=class{observe(){} unobserve(){} disconnect(){}};   // nothing has a size here
const later=setTimeout;global.setTimeout=(f,ms)=>{const t=later(f,ms);if(ms>=1000)t.unref();return t};   // the page's polling does not keep node running after a test
Object.defineProperty(globalThis,'localStorage',{value:{getItem(k){if(broken)throw 1;return STORE[k]??null},setItem(k,v){if(broken)throw 1;STORE[k]=v}}});
global.document={createElement:t=>new N(t),createElementNS:(_,t)=>new N(t),addEventListener(k,f){if(k==='keydown')keys=[f]},querySelector:()=>modal,activeElement:null};
const esc=()=>{let kept=false;keys[0]({key:'Escape',preventDefault(){},stopPropagation(){kept=true}});return kept};
global.window={AnagnoMap:{create:(_,o)=>{mapPick=o.onSelect;return{show(){},select(){}}}}};
const T=(id,c,...p)=>({id,title:id,category_id:c,prereqs:p,mastery:'todo',resources:[],resources_status:'done',practice_prompts:[]});
const DOC={id:'q',subject:'Q',categories:['A','B','C'].map(id=>({id,title:id})),topics:[T('a1','A'),T('a2','A'),T('b1','B','a1'),T('c1','C')]};
const boot=async()=>{const root=new N('div');await C.create({root,getJSON:async p=>p==='/api/curricula'?{curricula:[DOC]}:DOC,calm:()=>true}).open();
 const cls=c=>root.all().filter(n=>n.classList.contains(c));
 const seen=c=>cls(c).find(n=>!n.hidden);
 return{open:id=>cls('cu-i').find(n=>n.dataset.key===id).click(),up:()=>seen('cu-bk').click(),press:v=>root.all().find(n=>n.dataset.v===v).click(),
  at:()=>[!!seen('cu-t'),!!seen('cu-d'),seen('cu-bk')?.textContent??'',seen('cu-d')?cls('cu-d')[0].all().filter(n=>n.tag==='h2')[0].textContent:''],text:()=>cls('cu-d')[0].textContent,heads:()=>cls('cu-g'),cat:i=>cls('cu-g')[i].click(),link:t=>cls('cu-a').find(n=>n.textContent===t).click(),view:v=>root.all().find(n=>n.dataset.v===v&&n.tag==='button').click(),
  read:()=>cls('cu-g').map((h,i)=>[h.at['aria-expanded'],cls('cu-l')[i].classList.contains('shut')])}};
const KEY='anagno.curriculum.collapsed.q';
"""
OPEN, SHUT = ["true", False], ["false", True]


@node_only
def test_categories_collapse_persist_and_open_for_a_followed_topic() -> None:
    d = _node(PAGE + """(async()=>{const R={};let p=await boot();R.start=p.read();
    const h=p.heads()[0];R.head=[h.tag,h.type,h.textContent,h.kids[0].tag,h.kids[0].at['aria-hidden']];
    p.cat(1);p.cat(2);R.shut=p.read();R.saved=STORE[KEY];
    p=await boot();R.reload=p.read();p.open('a1');p.link('b1');p.up();R.link=p.read();R.linkSaved=STORE[KEY];
    p.cat(0);p.view('map');mapPick('c1');p.view('list');R.map=p.read();
    p.cat(0);R.again=p.read();
    STORE={[KEY]:'{bad'};R.corrupt=(await boot()).read();
    broken=true;p=await boot();p.cat(0);R.noStorage=p.read();console.log(JSON.stringify(R))})()""")
    assert d["start"] == d["corrupt"] == d["again"] == [OPEN] * 3
    assert d["head"] == ["button", "button", "A0/2", "svg", "true"]
    assert d["shut"] == d["reload"] == [OPEN, SHUT, SHUT] and json.loads(d["saved"]) == ["B", "C"]
    assert d["link"] == [OPEN, OPEN, SHUT] and json.loads(d["linkSaved"]) == ["C"]
    assert d["map"] == [SHUT, OPEN, OPEN]
    assert d["noStorage"] == [SHUT, OPEN, OPEN]


@node_only
def test_the_list_has_three_levels_and_escape_goes_up_one() -> None:
    d = _node(PAGE + """(async()=>{const R={};DOC.topics[0].problems=[{id:'p',title:'P one'},{id:'q',title:'P two'}];const p=await boot();
    R.start=p.at();R.home=esc();p.open('a1');R.topic=p.at();R.text=p.text();p.press('set');R.set=p.at();
    modal={};R.modal=[esc(),p.at()];modal=null;R.esc=[esc(),p.at()];p.link('b1');R.link=p.at();R.empty=p.text();R.esc2=[esc(),p.at()];
    p.open('a1');p.view('map');R.map=[esc(),p.at()];p.view('list');R.back=p.at();console.log(JSON.stringify(R))})()""")
    directory, topic, sheet = [True, False, "", ""], [False, True, "← Q", "a1"], [False, True, "← a1", "Problem set"]
    assert d["start"] == d["back"] == directory and d["home"] is False       # Escape on the directory is the window's own
    assert d["topic"] == topic and "2 problems" in d["text"] and "P one" not in d["text"]
    assert d["set"] == sheet and d["modal"] == [False, sheet] and d["esc"] == [True, topic]
    assert d["link"] == [False, True, "← Q", "b1"] and "No problems yet" in d["empty"] and d["esc2"] == [True, directory]
    assert d["map"] == [False, [False, True, "", "a1"]]


SHEET = """
global.window.AnagnoProblems=require(PROBLEMS);const wait=()=>new Promise(r=>setTimeout(r,20));
const real={id:'p1',title:'P one',source_title:'S',excerpt:'Compute.',verified:true,kind:'web',url:'https://a.org/s'};
Object.assign(DOC.topics[0],{problems:[real,{...real,id:'p2',title:'P two',solution_url:'https://a.org/sol.pdf',solution_page:2},{...real,id:'p3',title:'P three',answer_id:'n1'}],
 practice_prompts:['Do x.'],practice:[{id:'ai-1',text:'Do x.',answer_id:''}],tasks:{problem_set:{status:'in_progress',credits:0}}});DOC.answers=[{id:'n1',problem_id:'p3',topic_id:'a1',title:'P three'}];
const box={page:3,x:.1,y:.2,w:.5,h:.1};let hold=null;const REAL={   // the core, for a real problem: only p2 has an official solution
 view:async()=>({shown:'crop',regions:[box,{...box,page:4}],official:false}),text:async()=>({statement_md:'Clean words'}),
 answer:async p=>{if(hold)await hold;if(p.id==='p2')return{official:{url:'https://a.org/sol.pdf',source_id:'',page:28,regions:[box]}};
  p.answer_id='w-'+p.id;DOC.answers.push({id:p.answer_id,problem_id:p.id,topic_id:'a1',title:p.title,origin:'ai'});return{answer:{id:p.answer_id,note:'By the model',origin:'ai'}}}};
const sent=[],posts=[],opened=new Set(['set']);let chats=0,fail=false,EXTRA={};
const start=async()=>{const root=new N('div'),cu=C.create({root,...EXTRA,calm:()=>true,chat:()=>{chats++},send:(t,k)=>{sent.push([t,k]);opened.add(k.problem_id||'set')},tex(){},md:(el,t)=>{el.textContent=t},
 getJSON:async p=>p==='/api/curricula'?{curricula:[DOC]}:p.includes('/answers/')?{answer:{id:'n1',note:'Saved words'}}:DOC,
 postJSON:async(p,b)=>{posts.push(p);if(fail)return{status:500,body:{}};const own=/problems\\/(\\w+)\\/(\\w+)$/.exec(p);if(own&&own[2]!=='search')return{status:200,body:{ok:true,...await REAL[own[2]](DOC.topics[0].problems.find(x=>x.id===own[1]))}};if(p.endsWith('/answer')){DOC.topics[0].practice[0].answer_id='w1';return{status:200,body:{ok:true,id:'w1',answer:{id:'w1',note:'Written words',origin:'ai'}}}}
  return{status:200,body:{ok:true,resumed:opened.has(b.problem_id||'set')}}}});await cu.open();
 const cls=c=>root.all().filter(n=>n.classList.contains(c)),v=x=>root.all().find(n=>n.dataset.v===x);
 return{cls,v,event:cu.event,view:x=>v(x).click(),text:()=>cls('cu-d')[0].textContent,hit:async x=>{v(x).click();await wait()},open:async()=>{cls('cu-i')[0].click();v('set').click();await wait()}}};
"""


def _sheet(code: str) -> Any:
    head = SHEET.replace("require(PROBLEMS)", f"require({json.dumps(str(UI / 'curriculum_problems.js'))})")
    return _node(PAGE + head + "(async()=>{const R={},p=await start();" + code + "console.log(JSON.stringify(R))})()")


@node_only
def test_the_row_of_the_set_has_one_way_in_and_a_plain_status() -> None:
    d = _sheet("""p.cls('cu-i')[0].click();const row=p.cls('cu-vr')[0];R.text=row.textContent;R.buttons=row.all().filter(n=>n.tag==='button').map(n=>n.textContent);
    row.click();R.sheet=p.text().startsWith('Problem set');R.quiet=[sent.length,posts.length,chats];""")
    assert d == {"text": "2.Problem set3 problems10 crIn progress", "buttons": ["Problem set"], "sheet": True, "quiet": [0, 0, 0]}


@node_only
def test_view_answer_never_writes_in_the_chat() -> None:
    d = _sheet("""await p.open();R.words=['p1','p2','p3','ai-1'].map(i=>[p.v('an-'+i).textContent,!!p.v('mk-'+i),!!p.v('cp-'+i)]);R.first=p.text();
    for(const i of ['p1','p2','p3','ai-1'])await p.hit('an-'+i);R.all=p.text();R.solution=p.cls('cu-av')[1].all().find(n=>n.tag==='a').href;R.image=p.cls('cu-pg')[0].kids[0].src;
    await p.hit('an-ai-1');R.hidden=p.text().includes('Written words');await p.hit('an-ai-1');R.again=p.text().includes('Written words');R.posts=posts;R.quiet=[sent.length,chats];""")
    assert d["words"] == [["View answer", False, False]] * 4
    assert not any(x in d["first"] for x in ("Saved words", "Written words", "By the model", "Official", "answerAdd", "Replace answer"))
    assert all(x in d["all"] for x in ("AI-written answerBy the modelReplace answer", "Official solution, p. 28Replace answerCrop from PDF", "Saved wordsReplace answer", "AI-written answerWritten words"))
    assert "No answer saved yet" not in d["all"] and "Add answer" not in d["all"]
    assert d["solution"] == "https://a.org/sol.pdf#page=28" and d["image"] == "/api/curriculum/q/topics/a1/problems/p2/solution/0"
    assert d["hidden"] is False and d["again"] is True and d["quiet"] == [0, 0]
    top = "/api/curriculum/q/topics/a1"
    assert d["posts"] == [f"{top}/problems/p1/answer", f"{top}/problems/p2/answer", f"{top}/practice/ai-1/answer"]          # each once; the user's own needs none


PRINTED = "Object.assign(DOC.topics[0].problems[0],{kind:'pdf',page:3,statement:'b r o k e n'});"


@node_only
def test_a_printed_problem_is_its_picture_and_can_be_read_as_text() -> None:
    d = _sheet(PRINTED + """await p.open();const pics=()=>p.cls('cu-pg').flatMap(b=>b.kids.map(i=>i.src));R.first=p.text();R.pics=pics();R.width=p.cls('cu-pg')[0].kids[0].style.width;const node=p.cls('cu-pg')[0];
    R.button=p.v('tx-p1').textContent;R.web=!!p.v('tx-p2');await p.hit('tx-p1');R.text=p.text();R.none=pics();R.back=p.v('tx-p1').textContent;await p.hit('tx-p1');R.again=[pics().length,p.cls('cu-pg')[0]===node];await p.hit('tx-p1');R.posts=posts;""")
    top = "/api/curriculum/q/topics/a1/problems/p1"
    assert "b r o k e n" not in d["first"] and d["pics"] == [f"{top}/image/0", f"{top}/image/1"] and d["width"] == "460px"
    assert (d["button"], d["back"], d["web"]) == ("Text", "Original", False) and "Clean words" in d["text"] and d["none"] == []
    assert d["again"] == [2, True] and d["posts"] == [f"{top}/view", f"{top}/text"]          # found once, read once, and not loaded again


@node_only
def test_an_unsure_place_shows_the_page_and_no_pdf_the_text() -> None:
    d = _sheet(PRINTED + "REAL.view=async()=>({shown:'page',regions:[]});await p.open();R.page=[p.cls('whole').length,p.text().includes('b r o k e n')];")
    assert d["page"] == [1, False]
    d = _sheet(PRINTED + "REAL.view=async()=>({shown:'text',regions:[]});await p.open();R.text=[p.cls('cu-pg').length,p.text().includes('b r o k e n'),!!p.v('tx-p1')];")
    assert d["text"] == [0, True, False]
    d = _sheet(PRINTED + "DOC.topics[0].problems[0].crop_path='x.png';await p.open();R.crop=[p.cls('cu-pc').length,p.cls('cu-pg').length,p.text().includes('b r o k e n')];R.posts=posts;")
    assert d == {"crop": [1, 0, False], "posts": []}                                        # the user's own crop comes first


@node_only
def test_the_panel_stays_open_when_its_answer_arrives_and_offers_to_replace_it() -> None:
    d = _sheet("""await p.open();let go;hold=new Promise(r=>{go=r});await p.hit('an-p1');const says=()=>p.cls('cu-wr')[0].textContent,own=DOC.topics[0].problems[0];R.phases=[says()];
    for(const x of ['searching','writing']){own.answer_phase=x;await p.event({id:'q'});await wait();R.phases.push(says())}delete own.answer_phase;R.wait=p.v('an-p1').textContent;go();hold=null;await wait();
    R.there=[p.text().includes('By the model'),p.v('an-p1').textContent,p.v('ra-p1').textContent];
    DOC.answers=DOC.answers.map(a=>a.id==='w-p1'?{...a,origin:undefined}:a);await p.hit('an-p1');await p.hit('an-p1');R.n=posts.length;""")
    assert d.pop("phases") == ["Opening the answer...", "Finding an answer online...", "Writing an answer..."]          # what the core says it does
    assert d == {"wait": "Hide answer","there": [True, "Hide answer", "Replace answer"], "n": 1}


@node_only
def test_an_answer_says_where_it_is_from() -> None:
    d = _sheet("""await p.open();const real=REAL.answer;REAL.answer=async x=>{const r=await real(x);if(r.answer)Object.assign(r.answer,{online:'none'});return r};await p.hit('an-p1');R.none=p.text();
    await p.hit('an-p1');DOC.topics[0].problems[0].answer_id='';const Q=await start();REAL.answer=async x=>{x.answer_id='web1';DOC.answers.push({id:'web1',problem_id:x.id,topic_id:'a1',title:'P',origin:'web'});return{answer:{id:'web1',note:'From a page',origin:'web',url:'https://www.uni.test/sol'}}};
    await Q.open();await Q.hit('an-p1');R.web=Q.text();R.link=Q.cls('cu-av')[0].all().find(n=>n.tag==='a').href;DOC.topics[0].problems_status='loading';const L=await start();await L.open();R.search=L.text();""")
    assert "No answer found online; written by AI.By the model" in d["none"] and "AI-written answer" not in d["none"]
    assert "Answer found online, uni.testFrom a page" in d["web"] and d["link"] == "https://www.uni.test/sol" and "written by AI." not in d["web"]
    assert "Looking for real problems and checking each one (usually under a minute)." in d["search"]


@node_only
def test_the_panel_beside_the_map_unfolds_and_folds_back() -> None:
    d = _node(PAGE + """(async()=>{const R={},p=await boot();p.view('map');mapPick('b1');R.panel=p.text();p.press('unfold');R.wide=[p.at(),p.text()];p.press('set');R.set=p.at();p.up();R.esc=esc();R.back=[p.at(),p.text()];
    p.press('unfold');p.link('a1');R.link=p.at();p.up();R.other=p.at();p.press('unfold');p.view('list');R.list=p.at();p.open('b1');R.topic=p.text();console.log(JSON.stringify(R))})()""")
    beside = [False, True, "", "b1"]
    assert "Builds on" not in d["panel"] and "Unlocks" not in d["panel"] and "Unfold" in d["panel"]
    assert d["wide"][0] == [False, True, "← Map", "b1"] and "Builds on a1." in d["wide"][1] and "Unfold" not in d["wide"][1]
    assert d["set"] == [False, True, "← b1", "Problem set"] and d["esc"] is True and d["back"] == [beside, d["panel"]]          # Escape folds it, too
    assert d["link"] == [False, True, "← Map", "a1"] and d["other"] == [False, True, "", "a1"]
    assert d["list"] == [True, False, "", ""] and "Builds on a1." in d["topic"] and "Unfold" not in d["topic"]


@node_only
def test_an_answer_that_could_not_be_written_says_so_and_can_be_asked_for_again() -> None:
    d = _sheet("""await p.open();fail=true;await p.hit('an-ai-1');R.failed=p.text();fail=false;p.cls('cu-wr')[0].all()[0].click();await wait();R.now=p.text();R.n=posts.length;""")
    assert "could not be written" in d["failed"] and "Written words" in d["now"] and "could not" not in d["now"] and d["n"] == 2


@node_only
def test_a_problem_that_a_new_search_replaced_goes_when_its_answer_is_asked_for() -> None:
    d = _sheet("""await p.open();REAL.answer=async()=>{throw new Error('not found')};const [old,...rest]=DOC.topics[0].problems;R.before=!!p.v('an-p1');
    DOC.topics=[{...DOC.topics[0],problems:[{...old,id:'new1',title:'P new'},...rest]},...DOC.topics.slice(1)];const S=await start();await S.open();R.after=[!!S.v('an-p1'),!!S.v('an-new1')];
    const seen={...DOC,topics:[{...DOC.topics[0],problems:[old,...rest]},...DOC.topics.slice(1)]},now=DOC.topics;DOC.topics=seen.topics;const Q=await start();await Q.open();DOC.topics=now;
    await Q.hit('an-p1');R.text=Q.text();R.gone=[!!Q.v('an-p1'),!!Q.v('an-new1')];""")
    assert d["before"] is True and d["after"] == d["gone"] == [False, True] and "could not be written" not in d["text"] and "P new" in d["text"]


@node_only
def test_submit_solution_stands_in_the_bar_and_never_at_an_answer() -> None:
    d = _sheet("""const got=[],boards=[];EXTRA={submit:(b,w)=>got.push([b.textContent,w.task,w.board.key,w.board.statement]),board:b=>boards.push(b.key)};p.cls;const P2=await start();await P2.open();
    P2.cls('pri')[0].onclick();for(const i of ['p1','p2','p3','ai-1'])await P2.hit('an-'+i);await P2.hit('ob-p1');R.got=got;R.boards=boards;R.quiet=[sent.length,chats];R.text=P2.text();
    P2.view('map');R.map=P2.text();""")
    where = {"curriculum_id": "q", "topic_id": "a1", "task_kind": "problem_set"}
    assert [g[:3] for g in d["got"]] == [["Submit solution", where, "q/a1/problem_set"]] and d["boards"] == ["q/a1/p1"] and d["quiet"] == [0, 0]
    assert all(x in d["text"] for x in ("By the model", "Official solution", "Saved words", "Written words", "Replace answer")) and "Submit solution" not in d["text"]      # the sheet, below the bar
    assert "By the model" in d["map"] and "Submit solution" not in d["map"]
    assert "Get marked" not in d["text"] and "Work against someone" not in d["text"]


@node_only
def test_a_task_row_has_start_alone_and_the_tutorial_opens_the_board() -> None:
    d = _sheet("""const boards=[];EXTRA={board:b=>boards.push([b.key,b.statement])};const P2=await start();P2.cls('cu-i')[0].click();R.rows=P2.cls('cu-v')[0].kids[0].kids.map(r=>r.textContent);R.labels=P2.cls('cu-v')[0].all().filter(n=>n.tag==='button').map(n=>n.textContent);
    await P2.hit('task-tutorial');R.tutorial=[boards.slice(),sent.length,posts.slice()];await P2.hit('task-feynman');R.back=[boards.length,sent.map(s=>s[1].task_kind)];""")
    assert d["rows"][0] == "1.Teach back10 crStart" and d["rows"][2] == "3.Tutorial10 crStart" and d["labels"] == ["Start", "Problem set", "Start"]
    assert d["tutorial"] == [[["q/a1/tutorial", "a1"]], 0, ["/api/curriculum/q/topics/a1/task"]] and d["back"] == [1, ["feynman"]]


@node_only
def test_without_the_chooser_the_set_goes_on_in_the_chat() -> None:
    d = _sheet("""await p.open();const top=p.cls('pri')[0];R.name=top.textContent;const click=async()=>{top.onclick();await wait()};
    await click();R.resumed=[sent.length,chats];opened.delete('set');await click();R.fresh=sent[0];fail=true;await click();R.failed=[sent.length,p.text()];""")
    where = {"curriculum_id": "q", "topic_id": "a1", "task_kind": "problem_set"}
    assert d["name"] == "Submit solution" and d["resumed"] == [0, 1]
    assert d["fresh"][1] == where and "P one" in d["fresh"][0] and "P two" in d["fresh"][0] and d["failed"][0] == 1 and "could not be opened" in d["failed"][1]


@node_only
def test_each_end_of_a_search_has_its_own_words() -> None:
    def said(**k: Any) -> dict[str, Any]:
        return {"problems_status": "none", "problems_search": {"sources_read": 8, "rejected": 0, **k}}
    rows = [said(outcome="error"), said(outcome="no_sources", sources_read=0), said(outcome="none_suitable"), said(outcome="none_suitable", sources_read=1),
            said(outcome="failed_verification", rejected=3), said(outcome="failed_verification", rejected=1), {}, {**said(outcome="none_suitable"), "problems_status": "loading"}]  # fmt: skip
    got = _node(f"const Q=require({json.dumps(str(UI / 'curriculum_problems.js'))});console.log(JSON.stringify({json.dumps(rows)}.map(Q.searched)))")
    assert got == ["The search did not work. Try again.", "No readable problem sources found.", "Read 8 sources; none had a suitable problem.",
                   "Read 1 source; none had a suitable problem.", "Read 8 sources; 3 candidates failed verification.", "Read 8 sources; 1 candidate failed verification.", "", ""]


@node_only
def test_a_star_toggle_shows_in_the_list_and_the_header_and_is_undone_when_not_saved() -> None:
    d = _node(PAGE + """(async()=>{const sent=[];let fail=false;DOC.topics[0].starred=true;DOC.topics[0].star_reason='Asked often';
    const root=new N('div');await C.create({root,getJSON:async p=>p==='/api/curricula'?{curricula:[DOC]}:DOC,calm:()=>true,
     postJSON:async(p,b)=>{sent.push([p,b]);return fail?{status:500,body:{}}:{status:200,body:{ok:true}}}}).open();
    const cls=c=>root.all().filter(n=>n.classList.contains(c)),star=()=>cls('cu-sb')[0],row=()=>cls('cu-i')[0].click();row();
    const read=()=>{const a=[star().at['aria-pressed']],why=cls('cu-why').map(n=>n.textContent);cls('cu-bk')[0].click();a.push(cls('cu-i').map(b=>b.kids.some(k=>k.tag==='svg')),why);row();return a};
    const R={tag:star().tag,name:star().at['aria-label'],on:read()};star().click();R.off=read();star().click();R.again=read();
    fail=true;star().click();await new Promise(r=>setTimeout(r,20));R.failed=read();R.sent=sent;console.log(JSON.stringify(R))})()""")
    on = ["true", [True, False, False, False], ["Asked often"]]
    assert d["tag"] == "button" and d["name"] and d["on"] == d["again"] == d["failed"] == on
    assert d["off"] == ["false", [False] * 4, []]
    assert d["sent"] == [["/api/curriculum/q/topics/a1/star", {"starred": v}] for v in (False, True, False)]


@node_only
def test_a_star_on_the_map_follows_its_own_title_and_touches_nothing_else() -> None:
    d = _node(LAYOUT.replace("TOPICS", json.dumps(GRAPH)))
    lines = [p for path in d["paths"] for p in _points(path)]
    labels = _node(f"console.log(JSON.stringify({json.dumps([n['lines'] for n in d['nodes']])}.map(l=>[M.label(l,s=>s.length*7,true),M.label(l,s=>s.length*7,false)])))")
    for n, (b, plain) in zip(d["nodes"], labels, strict=True):
        end, middle = len(n["lines"][-1]) * 3.5, 15 + 12 - 5 + (len(n["lines"]) - 1) * 17       # of the last line of the title
        assert 2 <= b["star"]["x"] + 1 - end <= 6 and abs(b["star"]["y"] + 7 - middle) < 1
        assert b["star"]["x"] + 13 <= b["x1"] and b["x0"] == plain["x0"] == -plain["x1"]        # on the background, which covers lines; the title stays centred
        x0, y0, x1, y1 = n["x"] + b["star"]["x"] + 1, n["y"] + b["star"]["y"] + 1, n["x"] + b["star"]["x"] + 13, n["y"] + b["star"]["y"] + 13
        assert not [p for p in lines if x0 < p[0] < x1 and y0 < p[1] < y1], n["id"]
        for m in d["nodes"]:
            assert m is n or x1 < m["x"] - 58 or x0 > m["x"] + 58 or y1 < m["y"] - 8 or y0 > m["y"] + m["below"], (n["id"], m["id"])


@node_only
def test_the_category_buttons_come_from_the_topics_and_need_two_categories() -> None:
    def doc(cats: list[str], topics: list[tuple[str, str]]) -> dict[str, Any]:
        return {"categories": [{"id": c, "title": c.upper()} for c in cats], "topics": [{"id": f"t{i}", "category_id": c, "mastery": m} for i, (c, m) in enumerate(topics)]}
    docs = [doc(["b", "a", "empty"], [("a", "done"), ("b", "todo"), ("a", "learning"), ("gone", "done")]), doc(["a"], [("a", "todo")]), doc(["a", "empty"], [("a", "todo")]), doc([], [("a", "todo")]), {"topics": []}]
    got = _node(f"console.log(JSON.stringify({json.dumps(docs)}.map(d=>C.chipsOf(d).map(g=>[g.id,g.title,g.done,g.own.map(t=>t.id)]))))")
    assert got == [[["b", "B", 0, ["t1"]], ["a", "A", 1, ["t0", "t2"]]], [], [], [], []]


@node_only
def test_highlighted_categories_split_the_lines_in_three() -> None:
    got = _node("""const on=(...a)=>new Set(a),pairs=[['a','a'],['a','b'],['b','c'],['c','c']];
    console.log(JSON.stringify([on(),on('a'),on('a','b')].map(s=>[['a','b','c'].map(c=>M.nodeState(s,c)),pairs.map(p=>M.edgeState(s,...p))])))""")
    assert got[0] == [[""] * 3, [""] * 4]
    assert got[1] == [["in", "out", "out"], ["in", "edge", "out", "out"]]
    assert got[2] == [["in", "in", "out"], ["in", "in", "edge", "out"]]       # the union


@node_only
def test_the_category_strip_previews_pins_several_and_forgets_them_with_the_curriculum() -> None:
    d = _node(PAGE + """(async()=>{const R={},said=[];window.AnagnoMap.create=()=>({show(){},select(){},filter:(ids,how)=>said.push([[...ids],how])});
    const ONE={...DOC,id:'one',subject:'One',categories:[{id:'A',title:'A'}]},root=new N('div');
    const page=C.create({root,getJSON:async p=>p==='/api/curricula'?{curricula:[DOC,ONE]}:p.endsWith('/one')?ONE:DOC,calm:()=>true});await page.open();
    const cls=c=>root.all().filter(n=>n.classList.contains(c)),strip=cls('cu-cs')[0],view=v=>root.all().find(n=>n.dataset.v===v&&n.tag==='button').click();
    const chips=()=>cls('cu-cc'),read=()=>chips().map(b=>[b.at['aria-checked'],b.classList.contains('over')]),last=()=>said[said.length-1],step=()=>[read(),last()];
    R.list=strip.hidden;view('map');R.map=strip.hidden;R.text=chips().map(b=>b.textContent);R.role=chips()[0].at.role;R.start=[read(),said.length];
    const [a,b]=chips();a.on.pointerenter({});R.hover=step();a.click();R.pin=step();a.on.pointerleave();b.on.pointerenter({});R.both=step();b.click();b.on.pointerleave();R.union=step();
    b.on.pointerenter({});b.click();R.off=step();b.on.pointerleave();view('list');R.hidden=strip.hidden;view('map');R.kept=read();
    await page.show({curriculum_id:'one',topic_id:'a1',task_kind:'tutorial'});view('map');R.one=strip.hidden;
    await page.show({curriculum_id:'q',topic_id:'b1',task_kind:'tutorial'});view('map');R.again=[strip.hidden,read()];console.log(JSON.stringify(R))})()""")
    off, over, on = ["false", False], ["false", True], ["true", False]
    assert (d["list"], d["map"], d["hidden"], d["one"]) == (True, False, True, True)
    assert d["text"] == ["A0/2", "B0/1", "C0/1"] and d["role"] == "checkbox" and d["start"] == [[off] * 3, 0]
    assert d["hover"] == [[over, off, off], [["A"], "peek"]] and d["pin"] == [[["true", True], off, off], [["A", "A"], "pin"]]
    assert d["both"] == [[on, over, off], [["A", "B"], "peek"]] and d["union"] == [[on, on, off], [["A", "B"], ""]]
    assert d["off"] == [[on, off, off], [["A"], "pin"]] and d["kept"] == [on, off, off]
    assert d["again"] == [False, [off] * 3]


@node_only
@pytest.mark.parametrize("name", [*NEW, "app.js"])
def test_scripts_parse(name: str) -> None:
    assert subprocess.run(["node", "--check", str(UI / name)], capture_output=True, timeout=20).returncode == 0


def test_page_hygiene_and_lazy_load() -> None:
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert 'data-tip="Curriculum" aria-label="Curriculum"' in html and 'title="Curriculum"' not in html      # one tooltip, not two
    assert "curriculum.js" not in html and "curriculum.css" not in html      # fetched when the tab is first opened
    assert not re.search(r"\son[a-z]+\s*=", html)
    for name in NEW:
        js = (UI / name).read_text(encoding="utf-8")
        assert "innerHTML" not in js and "insertAdjacentHTML" not in js
        assert not re.search(r"fit to view|reset view|recent(?:er|re)", js, re.IGNORECASE)
