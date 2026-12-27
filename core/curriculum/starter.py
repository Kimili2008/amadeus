"""The ordered first-run and replay curriculum."""

from core.curriculum.schema import build
from core.curriculum.store import CurriculumStore

GUIDE_VERSION = 3
PHASES = (
    ("1. Read first: how to learn with AI", (
        ("Why AI guardrails matter",
         "With GPT Base, students scored 48% higher in practice but 17% lower on unaided exams. GPT Tutor's guardrails mitigated that harm. In a separate trial, structured AI tutoring beat in-class active learning in less time.",
         "Ask the Home tutor about one concept you want to learn, and ask it to guide you step by step instead of giving the answer.",
         (("Generative AI Can Harm Learning - Bastani et al. (2024)",
           "https://scale.stanford.edu/publications/generative-ai-can-harm-learning", "paper"),
          ("AI tutoring outperforms in-class active learning - Kestin et al. (2025)",
           "https://pubmed.ncbi.nlm.nih.gov/40537565/", "paper"),
          ("How AI Could Save (Not Destroy) Education - Sal Khan (TED, 15 min)",
           "https://www.youtube.com/watch?v=hJP5GqnTrNo", "video"),)),
        ("Structure a topic list",
         "Put a Focus Question at the top of your map. Group concepts from broad to specific and link ideas across groups. Test yourself on those links over several days: spaced practice and self-testing beat rereading or highlighting.",
         "Write one Focus Question for a subject you want to master this month.",
         (("What is a Concept Map? - Novak & Canas (IHMC)",
           "https://cmap.ihmc.us/docs/conceptmap.php", "paper"),
          ("Improving Students' Learning With Effective Learning Techniques - Dunlosky et al. (2013)",
           "https://www.psychologicalscience.org/publications/journals/pspi/learning-techniques.html", "paper"),
          ("3 Levels of Mind Maps Every Student MUST Master - Justin Sung (19 min)",
           "https://www.youtube.com/watch?v=V8RxHtoLVTk", "video"),)),
    )),
    ("2. Build your own topic list", (
        ("Generate your first curriculum",
         "Turn a syllabus, notes or your Focus Question into a topic list. Compare List and Map. In Map, hover over a category to preview it or click to pin its filter.",
         "Click \"New curriculum...\" to generate your first topic list.",
         ()),
        ("Attach sources and problem sets",
         "Keep readings, notes and PDF problem sets with the topics they support. Open a topic to see its sources and problems together.",
         "Open one topic in your new curriculum and add a resource or explore \"Find real problems\".",
         ()),
    )),
    ("3. Practice actively", (
        ("Experience a Tutorial and Teach back",
         "ICAP distinguishes reading from explaining and discussing an idea. In a teaching experiment, students who explained the material outperformed the control group a week later (d = 0.79).",
         "Open a topic in your own curriculum and start a short Tutorial or Teach back.",
         (("The ICAP Framework - Chi & Wylie (2014)",
           "https://education.asu.edu/lcl/publications/chi-m-t-h-wylie-r-2014-icap-framework-linking-cognitive-engagement-active-learning", "paper"),
          ("Learning by teaching - Fiorella & Mayer (2013)",
           "https://www.sciencedirect.com/science/article/pii/S0361476X13000209", "paper"),
          ("How to study for exams - Evidence-based revision tips - Ali Abdaal (21 min)",
           "https://www.youtube.com/watch?v=ukLnPbIffxE", "video"),
          ("Study Tips - How to learn new content (Feynman Technique) - Ali Abdaal",
           "https://www.youtube.com/watch?v=fBXnxlLR0PY", "video"),)),
        ("Work on the Board",
         "Write by hand or click an empty line to type math rendered with KaTeX. When you pause on a difficult step, the tutor can offer a hint beside your work.",
         "Open the Board and write one line of math or sketch one derivation step.",
         (("The Expert Myth (Deliberate Practice) - Veritasium (19 min)",
           "https://www.youtube.com/watch?v=5eW6Eagr9XA", "video"),)),
        ("Start a Study session",
         "Use the desk lamp to open Study room for a focused block. Strict lock starts off each session. Turn it on if you want it.",
         "Open Study room and start a short focus session.",
         ()),
    )),
    ("4. Retain and review", (
        ("Review cards and Footprints",
         "Recall an answer, leave time before the next attempt and mix topics to slow forgetting. FSRS schedules each review from the card's difficulty, stability and retrievability.",
         "Open Footprints to inspect your trace, then visit Review to create or grade a card.",
         (("Remembering What We Learn - Roediger & McDermott (2018)",
           "https://pmc.ncbi.nlm.nih.gov/articles/PMC6353106/", "paper"),
          ("The Algorithm (FSRS) - open-spaced-repetition",
           "https://github.com/open-spaced-repetition/awesome-fsrs/wiki/The-Algorithm", "guide"),
          ("How FSRS Works: The Tiny Memory Model Inside Anki (14 min)",
           "https://www.youtube.com/watch?v=VV0uti-b4VY", "video"),)),
    )),
    ("5. Customize", (
        ("Choose a plugin",
         "Anagno starts with a neutral text tutor. In Plugins, import or enable a persona, voice, look or proactive-calls pack. In Settings > General, choose a model or replay this guide.",
         "Open Plugins to check how packs and hash verification work.",
         ()),
    )),
    ("6. Compete", (
        ("Try a Competition match",
         "Test yourself in Sprint (50 min) or Deep (2 h 30). Accuracy comes first. Faster full-mark answers can break a tie. Friend matches are unrated unless everyone opts in.",
         "Open Competition to inspect match formats.",
         ()),
    )),
)

# Only carry progress between lessons that teach the same activity.
PREVIOUS = {
    3: "Build a topic list",
    4: "Resources and PDF problem sets",
    6: "Work on the Board",
    7: "Start a study session",
    8: "Footprints and Review",
    9: "Choose a plugin",
    10: "Sprint and Deep",
}


def _guide() -> dict:
    categories, lessons = [], []
    for phase, steps in PHASES:
        rows = []
        for title, summary, task, readings in steps:
            number = len(lessons) + 1
            rows.append([number, f"{number:02}. {title}", summary, 1, 1, [number - 1] if number > 1 else []])
            lessons.append((summary, task, readings))
        categories.append({"title": phase, "topics": rows})
    doc, _ = build({"categories": categories}, "How to use Anagno", "custom", "Starter guide", "Explore the study tools")
    doc.update(stage="ready", starter_guide=True, guide_version=GUIDE_VERSION)
    for topic, (summary, task, readings) in zip(doc["topics"], lessons, strict=True):
        topic.update(summary=summary, practice_prompts=[task], resources_status="done",
                     resources=[{"title": title, "url": url, "kind": kind} for title, url, kind in readings])
    return doc


def upgrade_guide(doc: dict) -> bool:
    if doc.get("starter_guide") is not True or doc.get("guide_version", 0) >= GUIDE_VERSION:
        return False
    fresh = _guide()
    old = {t["title"]: t for t in doc["topics"]}
    for number, topic in enumerate(fresh["topics"], 1):
        previous = old.get(topic["title"]) or old.get(PREVIOUS.get(number))
        if previous:
            topic.update({k: previous[k] for k in ("mastery", "starred", "star_reason", "tasks") if k in previous})
            topic["resources"].extend(r for r in previous.get("resources", []) if r.get("origin") == "user")
    doc.update(categories=fresh["categories"], topics=fresh["topics"], guide_version=GUIDE_VERSION)
    return True


def ensure_guide(store: CurriculumStore) -> str:
    for saved in store.all():
        if saved.get("starter_guide") is True and store.update(saved["id"], upgrade_guide):
            return saved["id"]
    return store.add(_guide())["id"]
