"""No real person's likeness in generated pictures and video.

One check for every route that turns words into a picture or a clip: the
media kit's painter (broker.py `MediaPort.paint`) and the businesses'
generation acts (acts.py, an act whose names say image or video). A prompt
that names a real person, or asks for someone's look-alike, is refused
before anything is sent or reserved, with a plain reason the run can act on
(describe an invented person instead).

What it catches, by code and nothing else (no model, no network):

  * asking for a likeness: "look-alike", "doppelganger", "deepfake", "face
    swap", "celebrity", "a famous actor", "in the likeness of", "looks like
    <Name>", "resembling <Name>", "dressed as <Name>", "impersonating ...";
  * a title before a name: "President Lincoln", "Dr. Fauci", "Queen
    Elizabeth", "Sir Elton";
  * a common given name followed by a capitalised word: "Bryan Cranston",
    "Taylor Swift", "Kim Jong Un"; place words after it ("Austin Street",
    "Victoria Station") and given names that are also ordinary words ("Rose",
    "Will", "Grace") are left out, so ordinary prompts pass;
  * a short list of public figures most often misused by one name or by
    their surname ("Obama", "Beyoncé", "Musk").

What it does not catch, and cannot: a person with a given name not on the
list and no title ("Zelenskyy speaking"), a name written all in lower case
apart from the listed ones, a description with no name ("the current
president of France"), and an uploaded photo (no route takes one). It is a
floor, not a guarantee: the voice is the other half (a voice is a designed
voice from the configuration, never anyone's recording; docs/media.md), and
a person who reviews what is published is the rest.

Standard library only.
"""

from __future__ import annotations

import re
import unicodedata

__all__ = ["refusal", "media_act", "strings", "REASON", "MEDIA_WORDS"]

REASON = ("it names a real person or asks for someone's look-alike; generated pictures and video never depict a real person "
          ": describe an invented person instead")

# Asking for a likeness, whoever it is.
_LOOKALIKE = re.compile(
    r"\b(?:look[\s-]?alikes?|doppel\s?g(?:a|ae)ngers?|deep\s?fakes?|face[\s-]?swap\w*|celebrit(?:y|ies)|"
    r"famous\s+(?:person|people|actors?|actress(?:es)?|singers?|rappers?|musicians?|athletes?|politicians?|influencers?|youtubers?|streamers?|"
    r"celebrit(?:y|ies)|faces?)|impersonat\w*|(?:in\s+the\s+)?likeness\s+of)\b", re.I)
# "looks like Tom", "resembling Smith", "dressed as Elvis": a likeness word, then a capitalised word.
_LIKE_A_NAME = re.compile(r"\b(?:looks?|looking|made\s+to\s+look)\s+(?:just\s+|exactly\s+)?like\s+(?:young\s+|old\s+)?[A-Z][\w'’-]+"
                          r"|\b(?:resembl\w*|dressed\s+as|disguised\s+as|posing\s+as)\s+(?:young\s+|old\s+)?[A-Z][\w'’-]+")
# A title before a capitalised name (then the word after it, to leave out a place: "Prince Edward Island", "King Street").
_TITLED = re.compile(r"\b(?:President|Senator|Governor|Mayor|Congress(?:man|woman)|Chancellor|Minister|Premier|Pope|King|Queen|Prince|Princess|"
                     r"Duke|Duchess|Sir|Dame|Lord|Lady|Mr|Mrs|Ms|Mx|Dr|Prof|Professor|Colonel|Rev|Reverend|Sheikh|Emperor|Empress|Tsar|Ayatollah)"
                     r"\.?\s+(?P<name>[A-Z][a-z'’-]+)(?:\s+(?P<after>[A-Za-z]+))?")
# Words that make a "given name + capitalised word" a place, a thing or a team, not a person.
_PLACE_WORDS = frozenset("""street st avenue ave road rd lane boulevard blvd drive way square place park garden gardens station bridge river lake
bay beach coast island islands harbour harbor port mountain mountains hill hills valley canyon falls forest desert city town village county state
hall cathedral church chapel temple tower castle palace museum gallery library school college university hospital hotel airport market centre
center stadium arena theatre theater building house street's memorial monument statue fountain falls creek peninsula strait sea ocean""".split())
# Common given names (all cultures the lab's prompts meet most), left out
# when the name is also an ordinary English word or a well-known place.
_GIVEN = frozenset("""aaron abdul abigail adam adele adrian ahmed aisha alan albert alejandro alex alexander alexandra alexis alfred ali alice
alicia alison amanda amelia amy ana andre andrea andrew andy angela angelina anna anne annie anthony antonio arnold arthur ashley barack
barbara ben benjamin bernie beth betty beyonce bob bobby brad bradley brandon brenda brian bridget britney brittany bruce bruno bryan caitlin
cameron carl carlos carol caroline catherine cathy charles charlie chloe chris christian christina christine christopher claire clara colin
connor courtney craig cristiano daniel danielle danny david deborah denise dennis derek diana diane donald donna doug douglas dwayne dylan
edward elena eli elijah elizabeth ella ellen elon elvis emily emma emmanuel eric erica erik ethan eva evan fatima felix fernando francis
frank fred freddie gabriel gary george gerald gina giorgia glenn gordon greg gregory gwyneth hannah harold harrison harry hayley heidi
helen henry hillary howard hugh hugo ian isaac isabel isabella jackie jacob jake james jamie jane janet jared jason javier jean jeff
jeffrey jennifer jenny jeremy jerry jesse jessica jim jimmy joan joe joel john johnny jonathan jorge jose joseph josh joshua juan judy julia
julian julie justin kamala karen karl kate katherine kathleen katie keanu keith kelly ken kendall kenneth kevin kim kimberly kristen kurt
kyle larry laura lauren leo leonardo lewis liam linda lionel lisa logan louis lucas lucy luis luke lydia madonna margaret maria marie
marilyn mario marissa martha martin mary matt matthew maya megan melania melissa meryl michael michelle miguel mike miley mohammed morgan
muhammad nancy naomi natalie nathan neil nicholas nick nicole nina noah oliver olivia omar oprah oscar pablo pamela patricia patrick paul
paula pedro penelope peter philip pierre rachel rafael ralph rebecca richard rick rihanna rishi rob robert roberto robin roger ronald
ronaldo rosa ross ruth ryan sally sam samantha samuel sandra sara sarah scarlett scott sean selena serena sergio shakira sharon shawn
sophia sophie stephanie stephen steve steven susan taylor ted teresa thomas tiffany tim timothy tina todd tom tommy tony tracy travis
tyler valerie vanessa vincent vladimir walter wayne wendy william xavier yasmin yuki zach zachary zoe""".split())
# Given names that are also ordinary words ("Will", "Rose"): a name only before a listed figure's surname ("bill gates").
_WORD_GIVEN = frozenset({"bill", "will", "mark", "rose", "grant", "jack", "grace", "frank", "joy", "hope", "dawn", "ruby", "pearl", "melinda"})
# Public figures most often named by one word (a mononym or the surname).
_ONE_NAME = frozenset("""obama trump biden harris putin zelensky zelenskyy macron merkel modi netanyahu erdogan xi jinping kardashian beyonce
rihanna madonna oprah zendaya shakira adele eminem kanye musk bezos zuckerberg gates jobs einstein cranston dicaprio swift""".split())
# Of those, the ones that are also ordinary words: only capitalised, and not first in the prompt.
_ONE_NAME_WORDS = frozenset({"gates", "jobs", "swift", "harris"})
_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]*")


def _plain(text: str) -> str:
    """Accents off (Beyoncé is beyonce), one space between words."""
    folded = unicodedata.normalize("NFKD", text)
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split())


# Words in an act's tool or name that say it makes a picture or a clip.
MEDIA_WORDS = frozenset({"image", "images", "img", "picture", "pictures", "photo", "photos", "video", "videos", "clip", "clips", "animation",
                         "animate", "avatar", "avatars", "portrait", "portraits", "illustration", "illustrate", "art", "artwork", "drawing",
                         "draw", "paint", "painting", "thumbnail", "thumbnails", "reel", "reels", "footage", "visual", "visuals"})


def media_act(*names: str) -> bool:
    """Does an act make a picture or a clip, by its tool's or its own name
    (`generate_video`, `make_image`, `gen-img`)?"""
    return any(word in MEDIA_WORDS for name in names for word in re.split(r"[^a-z0-9]+", str(name or "").lower()) if word)


def strings(value, depth: int = 0) -> list:
    """Every string in an act's arguments, nested lists and objects too."""
    if isinstance(value, str):
        return [value]
    if depth > 4:
        return []
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings(v, depth + 1)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in strings(v, depth + 1)]
    return []


def _bare(word: str) -> str:
    """A word as the lists hold it: lower case, no possessive."""
    low = word.lower().strip("'’-")
    return low[:-2] if low.endswith(("'s", "’s")) else low


def refusal(*texts: str) -> str:
    """'' when the words may go to a painter or a video model; else why not,
    naming the words that matched (the run sees its own prompt anyway)."""
    for raw in texts:
        if not isinstance(raw, str) or not raw.strip():
            continue
        text = _plain(raw)
        found = _LOOKALIKE.search(text) or _LIKE_A_NAME.search(text)
        if found:
            return f"{REASON} (\"{found.group(0)[:60]}\")"
        for titled in _TITLED.finditer(text):
            if not {_bare(titled.group("name")), _bare(titled.group("after") or "")} & _PLACE_WORDS:
                return f"{REASON} (\"{titled.group(0)[:60]}\")"
        words = [(m.group(0), m.start()) for m in _WORD.finditer(text)]
        for n, (word, start) in enumerate(words):
            low = _bare(word)
            if low in _ONE_NAME and (low not in _ONE_NAME_WORDS or (word[0].isupper() and start > 0)):
                return f"{REASON} (\"{word}\")"
            if low not in _GIVEN | _WORD_GIVEN or n + 1 >= len(words) or text[start + len(word):words[n + 1][1]].strip():
                continue
            after = words[n + 1][0]
            # "Taylor Swift", or "taylor swift" when the second word is a listed figure's.
            if (low in _GIVEN and word[0].isupper() and after[0].isupper() and _bare(after) not in _PLACE_WORDS) or _bare(after) in _ONE_NAME:
                return f"{REASON} (\"{word} {after}\")"
    return ""
