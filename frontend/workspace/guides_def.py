"""The guided workflows: what each is for and its steps. Each step names the blocks (pages_guided.BLOCKS) that do its work.

`stories`: IDs of the user stories a step works toward. `limits`: what RescueBox can't do yet, said plainly in the step.
"""

from __future__ import annotations

from dataclasses import dataclass, field

NO_STILLS = "RescueBox can't show videos as still frames yet. Videos open in a player."
NO_CHAT = ("RescueBox can't sort a phone's messages by person yet. It reads chats that were exported as text files, "
           "and transcripts of recordings.")


@dataclass
class Step:
    key: str
    title: str
    what: str
    why: str
    blocks: tuple[str, ...]
    stories: tuple[str, ...] = ()
    limits: tuple[str, ...] = ()


@dataclass
class Workflow:
    key: str
    situation: str  # how someone would describe what they have, on the start screen
    title: str
    summary: str
    icon: str
    case_label: str
    case_hint: str
    result: str
    steps: list[Step]
    opts: dict = field(default_factory=dict)


ADD_WHY = "RescueBox only reads your files and never changes them. Everything stays on this computer."
KNOWN = Step(
    "known", "Filter out known material",
    "Compare the files with lists of known material from your agency. Files that match are hidden from review but still counted.",
    "You only look at files that nobody has categorized yet.", ("known",), ("DET-4", "DET-19"))

WORKFLOWS: dict[str, Workflow] = {w.key: w for w in [
    Workflow(
        "tip", "I received a CyberTip from NCMEC", "Review a CyberTip from NCMEC",
        "An online platform reported suspected child sexual abuse material to NCMEC, and NCMEC sent the report to your agency.",
        "mark_email_unread", "CyberTip report number", "It's on the report from NCMEC. Your work is saved under this number.",
        "A summary of the CyberTip you received, to use in a search warrant application",
        [
            Step("add", "Start the case and add the files", "Choose the folder that holds the files you received from NCMEC with the CyberTip.",
                 ADD_WHY, ("evidence",), ("DET-1", "DET-2")),
            Step("authorize", "Confirm that you may view the files",
                 "Tick the box, then click Next. The later steps stay locked until you do.",
                 "Some files in a CyberTip need a warrant before anyone opens them, for example when the platform that reported them to NCMEC didn't open them itself. If you're not sure, ask a prosecutor.",
                 ("authorize",), ("DET-11",)),
            KNOWN,
            Step("review", "Review and categorize the rest", "Look at each picture and video once and choose a category. Copies of the same picture are grouped.",
                 "Your categories become the counts in the summary.", ("review",), ("DET-5", "DET-6", "DET-7", "DET-9"), (NO_STILLS,)),
            Step("result", "Create a summary of the CyberTip", "Get a summary of how many files you received, how many match known material, and how you categorized the rest.",
                 "You can copy from it when you write a search warrant application. It's for your agency: RescueBox doesn't send anything to NCMEC.", ("report",), ("DET-12",)),
        ]),
    Workflow(
        "device", "I have a seized computer, phone, or drive", "Review a seized device",
        "You have an examiner's export, a phone extraction (such as a Cellebrite .ufdr file), a drive, or files a platform returned under a warrant.",
        "devices", "Case number", "Use your agency's case number.",
        "A report on the files you found, where they were, and the conversations that may involve children",
        [
            Step("add", "Start the case and add the devices", "Choose a folder, a drive, or a phone extraction. If you have several devices, add each one.",
                 ADD_WHY, ("evidence",), ("DET-1", "DET-2"), ("RescueBox can't open forensic images such as .E01 files. Ask the examiner to export the files to a folder.",)),
            Step("process", "Let RescueBox process the files",
                 "RescueBox fingerprints each file and prepares pictures for comparison. You can also have it turn recordings and documents into text.",
                 "Fingerprints let it find known files and group copies. Text lets you search what people said and wrote.",
                 ("process", "transcribe", "documents"), ("DET-3", "DET-15")),
            Step("known", "Filter out known material", KNOWN.what + " Copies of the same picture are grouped when you review.", KNOWN.why, ("known",), ("DET-4", "DET-5", "DET-19")),
            Step("review", "Review and categorize the rest", "Look at each picture and video once and choose a category. The details beside each file show where it was and its dates.",
                 "Your categories become the counts in the report.", ("review",), ("DET-6", "DET-7", "DET-8", "DET-9"), (NO_STILLS,)),
            Step("talk", "Read the conversations", "Search for signs of contact with children, then read the conversations they came from.",
                 "People who ask a child's age, ask for images or secrecy, or arrange to meet may be abusing that child.", ("signs", "read"),
                 ("DET-13", "DET-14"), (NO_CHAT,)),
            Step("result", "Create the report", "Get a report with counts by category, where each relevant file was found, and the conversations you chose.",
                 "It's written so a prosecutor can read it without RescueBox.", ("report",), ("DET-10", "DET-14")),
        ], {"signs": ["age", "images", "secrecy", "meet"], "visual_only": True}),
    Workflow(
        "reported", "I know which files to look for", "Find the reported files on the seized devices",
        "A CyberTip you received from NCMEC, or a peer-to-peer download, named specific files, and you have the suspect's devices.",
        "find_in_page", "Case number", "Open the case if the CyberTip or download is already in RescueBox. Otherwise start one.",
        "A report on which reported files were on which device, and where",
        [
            Step("add", "Open the case and add the devices", "Add each seized device: a folder, a drive, or a phone extraction.", ADD_WHY, ("evidence",), ("DET-1", "DET-2")),
            Step("reported", "Add the reported files", "Add the files themselves, or a list of their hashes if that's all you have.",
                 "With the files, RescueBox can also find edited copies. With only hashes, it can find identical copies.", ("reported",), ("DET-16",)),
            Step("match", "Search every device", "RescueBox compares the reported files with every file on the devices.",
                 "One search covers all the devices.", ("match",), ("DET-16",)),
            Step("check", "Check each match yourself", "Compare each suggested match with the reported file and decide whether it's the same picture. The details beside it show where it was and its dates.",
                 "A match is a lead, not proof. Only the ones you confirm are listed as found.", ("check",), ("NOV-4", "DET-8")),
            Step("result", "Create the report", "Get a report that shows which reported files were on which device, and where.",
                 "It shows that the suspect's devices held the files that were reported.", ("report",), ("DET-10", "DET-16")),
        ]),
    Workflow(
        "victim", "I'm looking for a particular person", "Identify a child in new material",
        "Start with one picture, find the closest matches in any case, and tag the ones that belong together. For victim-identification specialists.",
        "person_search", "Case number", "Open the case that holds the new material, or start one.",
        "A referral package for NCMEC's Child Victim Identification Program, for your agency to submit",
        [
            Step("query", "Start with a picture", "Choose one picture of the child you want to identify, or of the place.",
                 "RescueBox uses it to find the pictures that look most like it.", ("query", "evidence_optional"), ("VID-1",)),
            Step("series", "Find the closest matches",
                 "RescueBox compares your picture with every case on this computer and lists the closest matches first. Tick the ones that belong together, then tag them.",
                 "Other pictures of the same child or room can hold clues that yours doesn't, and another case may already say who or where the child is.",
                 ("series",), ("DET-9", "VID-1", "VID-2", "VID-7"),
                 ("This searches only the cases in this RescueBox, not cases on other computers.", "It can't compare what videos show yet.")),
            Step("faces", "Compare faces with everyday photos", "Look for the faces in the pictures you tagged among the everyday photos on the suspect's devices.",
                 "It can show whether the child is part of the suspect's life.", ("faces",), ("VID-4",)),
            Step("clues", "Look for clues to the location", "Search the case for similar rooms, uniforms, and signs. The details beside each photo show the camera, date, and location saved in it, if any.",
                 "Small details can narrow down where the child is.", ("clues",), ("VID-3", "VID-5", "VID-6"),
                 ("RescueBox can't read the words on signs or clothing yet. Search for what the sign or clothing looks like.",)),
            Step("result", "Create the referral package", "Get a list of the files you tagged, with your findings.",
                 "Your agency submits the referral. RescueBox doesn't send anything.", ("findings", "report"), ("VID-8",)),
        ]),
    Workflow(
        "altered", "Someone reported a fake or altered image", "Check whether an image is AI-generated or altered",
        "Often images of students, reported by a student, a parent, or a school.", "image_search", "Report or case number",
        "Use any name you'll recognize later.", "A plain-language report for parents, school staff, and a prosecutor",
        [
            Step("add", "Add the reported images", "Put the images in a folder, then choose the folder. Every picture in it counts as a reported image. Screenshots are fine.",
                 ADD_WHY, ("evidence",), ("SRO-1",)),
            Step("check", "Check each image", "RescueBox looks for patterns that AI tools and photo editing leave in pictures of faces.",
                 "It gives you a first idea of what you're dealing with.", ("ai_check",), ("SRO-2",),
                 ("RescueBox can't tell an AI-generated image from an edited photo. It can only say whether it sees signs of either.",)),
            Step("original", "Look for related photos", "Choose where to look, such as the student's public photos. Then look for the original photo, and for other photos of the same person.",
                 "An original shows that the reported image was altered, and where it came from. Other photos can help you identify the student shown.",
                 ("images", "look_in", "original", "person"), ("SRO-3", "SRO-4")),
            Step("result", "Create the report", "Write down what you concluded, then get a short report in plain language.",
                 "You can use it to explain what you found, and how sure the tool is.", ("findings", "report"), ("SRO-5",)),
        ], {"visual_only": True}),
    Workflow(
        "sextortion", "Someone is being threatened or lured online", "Document sextortion or enticement from the victim's phone",
        "The victim or a parent agreed to have the phone extracted.", "sms_failed", "Case number", "Use your agency's case number.",
        "A dated record to support preservation requests and legal process to the right companies",
        [
            Step("add", "Start the case and add the phone", "Choose the victim's phone extraction.",
                 ADD_WHY + " The victim's own images stay hidden unless you choose to look at one.", ("evidence",), ("DET-1", "DET-2", "DET-17")),
            Step("talk", "Find and read the conversations", "Search for threats, demands, and requests for images, then read those conversations in order.",
                 "This is where the offender says who they are and what they want.", ("transcribe", "signs", "read"), ("DET-13",), (NO_CHAT,)),
            Step("details", "Gather the offender's details", "Choose the accounts, phone numbers, payment details, and threats that belong to the offender.",
                 "Companies delete records. These details tell you which ones to contact first.", ("details",), ("DET-18",)),
            Step("result", "Create the record", "Get a dated record of the offender's details and threats.",
                 "It supports preservation requests and legal process to the right companies.", ("report",), ("DET-18",)),
        ], {"signs": ["threat", "payment", "images", "age", "secrecy", "meet"]}),
]}


# ---------------------------------------------------------------------------
# Going back: which steps to go through again
# ---------------------------------------------------------------------------
# Which block makes each choice that later steps build on (the names are guide_changes.CHOICES), and which one runs each search.
MADE_IN = {"evidence": ("evidence", "evidence_optional"), "known": ("known",), "reported": ("reported",), "query": ("query",),
           "tags": ("series",), "looking_for": ("ai_check",)}
SEARCH = {"signs": "signs_job", "match": "match_job", "series": "series_job", "faces": "faces_job", "clues": "clue_job", "ai_check": "ai_job",
          "original": "original_job", "person": "person_job"}


def made_in(wf: Workflow, choice: str) -> int | None:
    """The step that makes this choice, if the workflow has one."""
    return next((i for i, s in enumerate(wf.steps) if set(s.blocks) & set(MADE_IN.get(choice, ()))), None)


@dataclass
class Standing:
    """What a change in an earlier step means for the others."""
    drift: dict[int, list[str]]  # step -> what changed in an earlier step since it was done
    stale: dict[int, list[str]]  # the same, with the steps whose own search is out of date

    @property
    def first(self) -> int | None:
        """Where to continue from."""
        return min(self.stale, default=None)

    @property
    def why(self) -> list[str]:
        return list(dict.fromkeys(w for i in sorted(self.stale) for w in self.stale[i]))


def standing(wf: Workflow, g: dict) -> Standing:
    """A step is gone through again when a choice made in an earlier step has changed since it was done, or when its own search
    is out of date. A choice never affects the steps before it: tagging a photo while looking for clues doesn't reopen the search for faces."""
    drift: dict[int, list[str]] = {}
    stale: dict[int, list[str]] = {}
    for i, s in enumerate(wf.steps):
        changed = {choice for choice, _ in g["drift"].get(s.key, [])}
        why = [text for choice, text in g["drift"].get(s.key, []) if (at := made_in(wf, choice)) is not None and at < i]
        if why:
            drift[i] = why
        own = [t for b in s.blocks for t in g["outdated"].get(SEARCH.get(b, ""), [])]
        if "evidence" in changed:  # said once: what to search for, and where, follow from the files
            own = [t for t in own if not any(t.startswith(w) for w in why) and not t.startswith("the images to search for")]
        if why or own:
            stale[i] = list(dict.fromkeys(why + own))
    if stale and (g["report_old"] or wf.steps[-1].key in g["done"]):  # the report comes after whatever is gone through again
        stale.setdefault(len(wf.steps) - 1, list(dict.fromkeys(w for i in sorted(stale) for w in stale[i])))
    return Standing(drift, stale)


def in_words(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1] if parts else ""


def steps_in_words(steps: list[int]) -> str:
    """"step 5", "steps 2 and 3", "steps 2 to 5". Counted from 0, said from 1."""
    a, b = min(steps) + 1, max(steps) + 1
    return f"step {a}" if a == b else f"steps {a} {'and' if b == a + 1 else 'to'} {b}"
