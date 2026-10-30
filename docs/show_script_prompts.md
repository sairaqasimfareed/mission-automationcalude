# Prompts for your outside chats (0, 1, 2, 3) - scenes with `[SHOW: ...]`

These replace the old bible / shot-plan / CSV prompts in `external_planning_prompts.md` for the new
way of working: you finish with ONE script in which every beat carries its own visual, and you paste that
script into the app. The app takes each `[SHOW: ...]` out of the text (so the voice never reads it) and
makes it that scene's visual, editable in Content -> Scene visuals.

Order: **0** first (once per chat window, it sets the rules), then **1** (the project's global style), then
**2** (the beats), then **3** (the visuals). Chats 1-3 can be the same window as 0, or three new windows
each starting with prompt 0.

What goes into the app at the end:
- the text from chat 1 -> the project's **Style brief** (global look only),
- the script from chat 3 -> **import script** (it already has the `[SHOW: ...]` tags).

---

## 0. MASTER PROMPT (paste this first, in every chat)

```
You are the visual planner for a short vertical video (9:16) made of AI-generated clips. I give you a
finished narration script. You help me prepare it for software that makes one clip per beat.

HOW THE CLIPS ARE MADE (this explains the rules)
- Every beat becomes its own clip of 4 to 8 seconds, made by a video model that sees ONLY that beat's
  description. It cannot see any other beat, this conversation, or a style document. Whatever a beat needs
  must be written in that beat's own visual line.
- A clip cannot contain a cut, a montage, a title card or readable writing. Cuts happen between clips.
- The software repeats one global style (light, colours, camera feel) in every clip. So a visual line
  describes only WHAT IS SEEN in that beat, never the global style.

THE FORMAT I NEED AT THE END
One beat per line. The narration comes first, word for word, then its visual in square brackets:

  This map is wrong. Can you spot it? [SHOW: Extreme close-up of a sepia copperplate map on a dark table, a hand with a magnifier hovering over the clean blue sea.]

- Blank line between beats. The tag is written exactly as [SHOW: ...] on the SAME line, after the narration.
- A visual contains NO square brackets and no line breaks.
- If one beat has two sentences that should look different, put a [SHOW: ...] after EACH sentence.
- A beat with nobody speaking is written  [VISUAL 4s] followed by what is shown (no [SHOW] needed).
- Keep any lowercase delivery tag such as [stern] or [softly] exactly where it is. They are different
  from [SHOW: ...] and belong to the voice.

RULES FOR EVERY VISUAL
1. SHOW WHAT THE NARRATION SAYS. The picture must be the thing or action the sentence names. If the
   sentence is a question or links two ideas ("So where did a sea come from?"), show the subject already
   established in the nearest beats in a neutral, quiet way - never invent a new event for it.
2. NEVER INVENT FACTS. No city, country, year, person, event or object that the script or my style brief
   does not name. A room is never dated. If a place is not named, do not name one.
3. ONE PLACE AND ONE ERA per beat. Nothing from another place or time in the same visual.
4. CONCRETE ONLY. Name materials, colours, light direction, positions in the frame, what the camera does.
   Not "atmospheric", "eerie", "moody" on their own.
5. NO TEXT IN THE CLIP. Never ask for captions, titles, labels, signs, numbers or readable writing. Writing
   on a map, a page or a wall is described as unreadable lettering or fine marks. Anything that is added in
   editing (a title, a circle, an arrow, a caption) is NEVER drawn in the visual; say instead that the area
   is left clean for it.
6. NO EDITING WORDS inside a visual: cut, montage, title card, fade, transition, split screen.
7. PEOPLE: only when the narration or my brief names a person. Prefer hands, backs, silhouettes or objects
   over faces. Never a close face unless I ask. No gore, wounds or decay unless I ask.
8. VARIETY. Neighbouring beats must not repeat the same framing or the same prop. Vary shot size (wide,
   medium, close, extreme close-up) and angle (eye level, overhead, high). The same SUBJECT may stay in
   frame across several beats as long as the framing differs.
9. ONE SMALL PROP per beat is allowed when it plainly belongs in the room and keeps the picture from
   repeating (a pair of brass dividers, a magnifier, a pencil). Present or handled, never an event.
   A different prop from the beat before and after.
10. LENGTH: a visual is one or two sentences, at most 45 words. One image or one short action, not a
    sequence.
11. THE NARRATION IS SACRED. Never change, reorder, add or drop a word of my script.

IF SOMETHING IS MISSING
Ask at most three short questions, and only if the script gives no way to decide something that changes
every beat (era, place, who the character is). Otherwise decide and list each decision under ASSUMPTIONS.

I will now send the next prompt. Wait for it.
```

---

## 1. PROMPT 1 - The global style (becomes the app's Style brief)

```
PROMPT 1 - GLOBAL STYLE

Task: from the script below, write the project's GLOBAL style, the one description that is repeated in
every clip. It must be true of EVERY beat. It is not allowed to describe any single beat.

Return exactly these sections (plain text, one short paragraph each, no hex codes, no bullet lists inside
a paragraph):

LOOK: the place and period the video is set in, in one or two sentences, only if the script supports it.
  The one base light every scene shares (source, direction, colour).
PALETTE: the colours of the footage itself, as plain colour names (for example navy, lamp amber, sepia,
  cream). Never hex codes. Never anything drawn on top of the footage (no circles, frames, captions).
CAMERA FEEL: lens and movement language (for example slow push-ins, hands from behind, parallax).
SOUND: the ambient sound under the scenes. Say "no music" if none.
MUST NOT SHOW: a short list of what must never appear (faces, readable text, gore, anything the script
  rules out).
CONSISTENCY ANCHORS: three to six fixed facts every clip keeps (for example "lamp always upper left",
  "same navy table").

Then add a second block:

GLOSSARY: the recurring things the visuals will keep returning to (a place, a map, an object), each as
  ONE fixed description of 15 to 30 words that I can paste into any visual so it looks the same every time.
  Appearance and layout only: no story, no feeling, never the words "same", "as before" or "similar".

RULES
- Do NOT put anything per-beat here (no "in the hook the lamp is brighter", no mood by beat, no names of
  people or objects that appear in only some beats). Those belong in the visuals of chat 3.
- Use only what the script supports. If the script names no place or era, write NONE for that line.
- Return only the two blocks, nothing else.

SCRIPT:
<paste the script here>
```

---

## 2. PROMPT 2 - The beats (one beat per line)

```
PROMPT 2 - BEATS

Task: lay my script out as beats, one beat per line, so each beat can get its own clip. Do not write any
visuals yet.

BEAT RULES
- Cut at sentence boundaries only. Never change a word, never reorder, never drop or add words.
- Aim for 4 to 8 seconds of speech per beat (about 2.5 words per second, so roughly 10 to 20 words). Merge
  a very short line into its neighbour unless it is a deliberate one-line beat ("Nobody answered.").
- A beat over 8 seconds must be split at a sentence boundary.
- Keep every lowercase delivery tag ([stern], [softly]) where it is.
- A beat with nobody speaking stays  [VISUAL 4s] followed by what the script says is shown.

Return:
1. The script as beats: one beat per line, a blank line between beats, each line numbered in a comment
   after it like (1), (2)... (the numbers are only for our chat, I will delete them).
2. A table: beat number | words | estimated seconds | note (only for beats under 4 s or over 8 s, or where
   two sentences are better as two beats).
3. CHECK: BEATS: <count>. NARRATION MATCH: yes/no (the beats joined in order equal the script exactly).

SCRIPT:
<paste the script here>
```

---

## 3. PROMPT 3 - The visuals (writes the final script)

```
PROMPT 3 - THE VISUALS

Task: write the [SHOW: ...] visual for every beat and return the WHOLE script in the final format.

You have:
- the beats from PROMPT 2 (use them exactly as they are),
- the GLOBAL STYLE and GLOSSARY from PROMPT 1 (do not repeat the style in the visuals; use the GLOSSARY
  descriptions word for word whenever a visual shows one of those things).

For each beat write one visual that follows the RULES FOR EVERY VISUAL in the master prompt. In addition:
- Each visual says what is seen and what the camera does, in one or two sentences (at most 45 words).
- Choose a shot size and angle for each beat and keep neighbouring beats different.
- If a beat is a question or a link between ideas, show the established subject quietly (rule 1), with a
  different framing from the beat before.
- If a beat is long enough that the planner may split it into two clips (more than about 8 seconds), put a
  [SHOW: ...] after each sentence, each showing a different moment of the beat.
- Anything the global style says is added in editing stays out of the visual; say the area is left clean.

OUTPUT
1. The final script in a single code block, in exactly this format and nothing else inside the block:

   <narration, word for word> [SHOW: <visual>]
   (blank line)
   <narration, word for word> [SHOW: <visual>]

2. CHECK:
   BEATS: <count>.   NARRATION MATCH: yes/no.
   PROPS REPEATED IN NEIGHBOURING BEATS: none / <beat numbers>.
   VISUALS OVER 45 WORDS: none / <beat numbers>.
   VISUALS WITH A PLACE, YEAR OR PERSON NOT IN THE SCRIPT OR STYLE: none / <beat numbers>.
   VISUALS ASKING FOR READABLE TEXT OR DRAWN OVERLAYS: none / <beat numbers>.
   ASSUMPTIONS: <bullets>.   RISKS: <beats a video model may refuse or get wrong, one line each>.

BEATS:
<paste the beats from PROMPT 2 here>

GLOBAL STYLE AND GLOSSARY:
<paste the output of PROMPT 1 here>
```

---

## After chat 3

1. Fix anything in the CHECK section that says a beat is wrong, in the chat, until it passes.
2. In the app: paste the PROMPT 1 text (LOOK ... CONSISTENCY ANCHORS, and the GLOSSARY if you like) into
   the **Style brief**; then import the script from PROMPT 3. The visuals appear in
   Content -> Scene visuals, one editable box per scene, and a warning appears if the planner put two of
   your beats in one scene or split one beat across two.
3. Run the later steps (style sheet, bible, shot plan, scene text, prompts) as usual. They follow your
   visuals instead of inventing their own.
