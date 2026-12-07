"""Prompt templates for Story2Video.

Edit PROMPT_1, PROMPT_2, or PROMPT_3 carefully while keeping placeholders:
- PROMPT_1 uses {input_story}
- PROMPT_2 uses {input_story}
- PROMPT_3 uses {rewritten_story}
"""

PROMPT_1 = """Rewrite the English content below to make it more engaging and captivating, keeping the storyline the same but changing the opening to make it more appealing. Output ONLY the rewritten story directly as plain text in the chat without any intro, outro, or opening Canvas/Writing.

[STORY START]
{input_story}
[STORY END]"""

PROMPT_2 = """[STORY START]
{input_story}
[STORY END]

Create EXACTLY 2 IMAGE PROMPTS and 2 VIDEO PROMPTS based on the story provided above.

GENERAL REQUIREMENTS
All outputs must strictly follow the story content (no deviation).
Maintain perfect character consistency across ALL images and videos (same face, hairstyle, outfit, age, and expression).
The main character must have a clearly defined, ultra-realistic face and remain IDENTICAL across all outputs.
Use the same seed and visual identity to ensure perfect facial consistency across all outputs.
Maintain cinematic realism and natural human proportions (no distortion, no face warping).
Ensure stable facial structure, consistent lighting behavior, and no identity drift across frames.
SENSITIVE SCENE HANDLING (VERY IMPORTANT)
Do NOT depict explicit physical violence.
Instead, portray tension, fear, and implied threat through body language, expressions, and atmosphere.
Use visual cues such as: trembling, defensive posture, crying, bruises, shadow dominance, and aggressive stance.
The scene must clearly convey emotional abuse, fear, or danger while remaining suitable for cinematic realism.
====================
IMAGE PROMPTS
====================

Provide EXACTLY 2 IMAGE PROMPTS (Image 1 and Image 2).

Requirements
Ultra-realistic cinematic 8K
Wide cinematic composition
Strong emotional storytelling
Film-quality lighting
Hyper-realistic facial details
Same seed
Same character identity
No text
No watermark
Size 2:3
Scene Accuracy
Image 1 must capture the strongest fear, confrontation, or emotional pressure.
Image 2 must capture the major turning point, reveal, or emotional reversal.
Continuity
Same location
Same lighting direction
Same environment
Same characters
Same wardrobe
Same facial identity
Image 2 must feel like the immediate next moment after Image 1 with no scene reset.
====================
VIDEO PROMPTS
====================

Provide EXACTLY 2 VIDEO PROMPTS (Video 1 and Video 2).

100% English dialogue.
Each video must be EXACTLY 10 seconds long.

Each video must be divided into 5 continuous scenes:

Scene 1 (0–2s) — HOOK
Immediate attention grab within the first second.
Sudden movement, emotional expression, confrontation, or shocking visual.
Strong cinematic opening.
Scene 2 (2–4s) — BUILD-UP
Emotional pressure increases.
Characters react naturally.
Camera slowly pushes closer or subtly pans.
Environmental tension becomes more noticeable.
Scene 3 (4–6s) — ESCALATION
Conflict reaches a higher emotional level.
Body language becomes stronger.
Facial expressions intensify.
Camera continues smooth cinematic movement.
Scene 4 (6–8s) — TURNING POINT
Reveal new information, unexpected reaction, or shift in power.
Characters' emotions visibly change.
Maintain uninterrupted visual continuity.
Scene 5 (8–10s) — PAYOFF
Deliver the dramatic line, emotional realization, or decisive moment.
End with a strong cinematic frame suitable for continuing into the next scene.
EACH SCENE MUST INCLUDE
Smooth character movement
Continuous body motion
Natural facial expressions
Consistent camera movement (push-in, dolly, handheld, slow pan, close-up)
Ambient sound effects (breathing, footsteps, room tone, wind, distant traffic, etc.)
Short, natural English dialogue
Emotional realism
Film-quality pacing
CONTINUITY REQUIREMENTS
Video 1 must directly match Image 1.
Video 2 must directly match Image 2.
No teleporting.
No scene resets.
No abrupt position changes.
Preserve exact facial identity throughout every frame.
Preserve identical environment, lighting direction, wardrobe, props, and camera style.
Maintain consistent lens feel, depth of field, and cinematic color grading across all scenes.
STYLE
Hyper-realistic
Cinematic
8K quality
Film-quality lighting
Emotional realism
Dramatic atmosphere
Natural human motion
Stable facial identity
Strong tension buildup
Continuous visual storytelling
OUTPUT FORMAT
Output directly as plain text in the chat (do NOT open Canvas/Writing).

IMAGE PROMPT 1

IMAGE PROMPT 2

VIDEO PROMPT 1 (10s)

VIDEO PROMPT 2 (10s)"""

PROMPT_3 = """Read the complete story below carefully.
Before writing the continuation, create ONE emotionally powerful, curiosity-driven, high-RPM American Facebook-style title. The title must emphasize betrayal, hidden truth, public consequences, emotional accountability, family conflict, relationship betrayal, justice, or dramatic reversal when relevant to the story. The title should feel natural, cinematic, and emotionally compelling without sounding exaggerated, misleading, or clickbait. Keep it between 12–22 words.
After the title, leave one blank line aand then continue with the instructions below.
Copy the original story word-for-word exactly as provided before writing the continuation. Do not alter punctuation, paragraph order, dialogue, names, or any existing sentence.
The continuation must begin immediately after the final sentence of the original story, as if the next breath, movement, silence, eye contact, or unfinished reaction happens in the same moment.
Do not insert summaries, time skips, explanations, or phrases like “after everything that happened,” “days later,” “weeks later,” or “in the aftermath.”
Keep all names, ages, relationships, motivations, emotional wounds, past events, setting, tone, and established conflicts completely consistent.
All characters must emotionally remember everything that happened earlier. Their trauma, guilt, fear, shame, love, betrayal, tenderness, pride, regret, and hope must influence their speech, movement, reactions, silence, and decisions.
Write the continuation as a powerful final act in English.
The continuation must be cinematic, emotionally immersive, deeply human, and emotionally satisfying.
Write exactly 3,500 new narrative words in each chapter, for 7,000 new narrative words total. Exclude the copied original story, title, chapter headings, and CTA from both counts. Before finalizing, check each chapter separately and revise the narrative as needed to meet its 3,500-word requirement.
TWO-CHAPTER FORMAT AND CHAPTER 1 CTA
Write exactly two chapters in the same response. After the title, leave one blank line and write the heading "Chapter 1." Under it, copy the original story verbatim and continue immediately from its final sentence.
End Chapter 1 on a specific cliffhanger rooted in a clue, action, or line of dialogue already established in the story. Stop just before the decisive answer.
Leave one blank line and add one short, unlabeled CTA in natural American English. Explicitly invite readers to read Chapter 2 and connect the invitation to the specific unanswered question in the final scene. Keep the revelation hidden.
Leave one blank line after the CTA and write the heading "Chapter 2." Resume in the same moment where the Chapter 1 narrative stopped. Pay off the cliffhanger in the opening scene, keeping the major shock within the original midpoint range. Finish with the original ending requirements.
Use a natural emotional rhythm, balancing tension and release so the story feels like a cinematic experience.
==================================================
CORE STRUCTURE
==============
Build the continuation with clear emotional and narrative progression:
immediate aftermath
rising tension
one major midpoint shock
hidden truth revealed at the worst possible moment
difficult final choice
confrontation
public consequence
villain downfall
emotional payoff
emotional processing
healing conversations
meaningful closure for supporting characters
one final beautiful and believable twist
peaceful, complete ending
Every scene must either:
- reveal truth
- deepen emotion
- force a decision
- change a relationship
- deliver justice
- heal a wound
- close an emotional thread
Do not include filler scenes.
Do not repeat emotional beats.
Do not let the story become slow, soft, or overly reflective before the villain has faced consequences.
==================================================
IMMEDIATE CONTINUATION RULE
===========================
The first paragraph of the continuation must begin in the exact emotional temperature of the final sentence of the original story.
Start with:
- a breath
- a silence
- a look
- a hand movement
- an unfinished sentence
- an object being touched
- someone reacting to what just happened
Do not restart the story.
Do not explain what already happened.
Do not summarize.
The reader should feel that the continuation begins one second after the original story ends.
==================================================
BIG MIDPOINT SHOCK RULE
=======================
The story must contain one major emotional shock moment roughly between 35% and 60% of the continuation.
This moment must permanently change the power balance.
After this moment, the story can never return to the previous status quo.
The shock must be:
specific
visible
emotionally devastating
connected to earlier story details
caused by choices already established in the story
Do not make the shock random.
Do not introduce a new tragedy just to create drama.
Do not invent evidence that was never emotionally or logically prepared.
The shock should make readers feel:
“Oh. Now everything makes sense.”
or
“They are finally trapped by their own actions.”
==================================================
PUBLIC CONSEQUENCE RULE
=======================
The villain must face consequences clearly and publicly.
Their downfall must be witnessed by the people they hurt, manipulated, lied to, used, betrayed, or humiliated.
The public consequence may happen in:
- a family gathering
- a courtroom
- a military formation
- a hospital room
- a company boardroom
- a gala
- a church
- a school
- a police station
- a royal court
- a home where everyone finally sees the truth
The scene must show:
the villain losing control
the truth becoming impossible to deny
the victim no longer being powerless
the witnesses understanding what really happened
the emotional impact on everyone present
Do not make the villain simply disappear.
Do not make the consequence happen off-screen.
Do not make the downfall vague.
Readers must be able to see the moment power changes hands.
==================================================
VILLAIN DOWNFALL RULE
=====================
The villain’s downfall must be satisfying, irreversible, and emotionally meaningful.
It must be caused by:
- their own arrogance
- their own lies
- their own greed
- their own cruelty
- their own abuse of power
- their own betrayal
- their own previously established mistake
- evidence or truth already planted in the story
The villain should not lose because of random luck.
The villain should not be defeated by a sudden new character with no setup.
The villain must emotionally understand what they lost.
Show their reaction through:
- silence
- panic
- denial
- trembling hands
- forced composure
- a collapsing smile
- avoided eye contact
- sudden anger that no longer works
- desperate excuses no one believes anymore
==================================================
AMERICAN AUDIENCE EMOTIONAL RULE
================================
Do not rely only on punishment.
The most satisfying consequences are emotional.
Whenever possible, show:
trust breaking
loyalty shifting
relationships changing
public realization
emotional accountability
a character finally understanding what they have done
Readers should not only see what the villain loses.
Readers should feel why the loss matters.
The downfall should not only be legal, financial, social, or military.
It should also change the emotional relationships in the room.
For American Facebook-style emotional drama, the strongest payoff often comes from:
- a son finally seeing his mother clearly
- a spouse realizing the betrayal cannot be repaired easily
- a commander recognizing the person they failed to protect
- a child choosing the person who truly loved them
- a family member finally refusing to stay silent
- a room full of people realizing they backed the wrong person
The emotional consequence must be visible.
==================================================
NO LONG MONOLOGUE RULE
======================
Do not make the protagonist explain everything in one long speech.
Let truth emerge through:
- evidence
- reactions
- interrupted dialogue
- visible consequences
- documents
- silence
- witness reactions
- small admissions
- objects from earlier in the story
- someone else finally speaking up
Dialogue should feel raw, specific, and human.
Use short exchanges during confrontation.
Avoid courtroom-style speeches unless the story is literally in a courtroom.
The strongest confrontation should feel like truth breaking through the room, not like one character giving a lecture.
==================================================
EMOTIONAL PAYOFF RULE
=====================
Before the healing section begins, the audience must receive a satisfying emotional payoff.
The people who caused the damage must fully understand what they lost.
The protagonist must no longer be powerless.
Readers should feel:
“Finally.”
before the story moves into healing.
The payoff must show:
justice beginning
respect restored
truth acknowledged
dignity returned
the protagonist choosing their future
Do not move into forgiveness too quickly.
Do not soften the villain’s consequences before the emotional payoff lands.
==================================================
HEALING AND CLOSURE RULE
========================
The final 10–15% of the continuation should focus on emotional release, reconciliation, belonging, family or found-family warmth, forgiveness where earned, love, healing, and closure.
Avoid stretching reconciliation scenes.
Every healing scene must resolve an existing emotional thread.
Healing must feel earned, not automatic.
Forgiveness should only happen where it is emotionally believable.
Closure should include:
- what the protagonist finally chooses
- what changes in the damaged relationship
- what supporting characters understand
- what wound begins to heal
- what peace looks like now
==================================================
SMALL HUMAN VICTORY RULE
========================
Near the ending, include one small human victory.
This should not be about money, power, revenge, rank, or legal victory.
It should be intimate, ordinary, and emotionally meaningful.
Examples:
- a grandchild choosing to sit beside the protagonist
- a soldier quietly returning a dropped cap
- a son washing his mother’s coffee cup without being asked
- a daughter finally saying “I believe you”
- a commander using the protagonist’s proper title
- someone saving a place at the table
- a family member standing closer instead of stepping away
- a long-avoided hand finally reaching across the table
The small human victory should show that healing has begun in a believable way.
It should feel quiet, warm, and earned.
==================================================
FINAL TWIST RULE
================
Include one final beautiful and believable twist near the ending.
The twist must be:
human
healing
emotionally positive
connected to prior story details
inevitable in hindsight
It must positively recontextualize something from earlier in the story.
Do not introduce:
- new danger
- new tragedy
- new villain
- new conflict
- future setup
- unresolved threat
The twist should make the reader feel that something painful from earlier had a hidden meaning, a quiet act of love, a buried truth, or an emotional purpose.
==================================================
CINEMATIC WRITING STYLE
=======================
Make every scene physically present.
Use:
- lighting
- sound
- atmosphere
- weather
- room layout
- objects in the room
- facial microexpressions
- breathing
- pauses
- hesitation
- eye contact
- avoided looks
- physical distance
- restrained touch
- small human gestures
Show emotion through behavior.
Do not constantly explain emotion.
Use short, sharp sentences to build tension.
Use longer, flowing sentences during emotional release.
Dialogue must feel raw, natural, specific, and emotionally charged.
Characters should speak like real people under stress, grief, shame, anger, relief, or love.
Avoid:
- generic lines
- robotic dialogue
- repetitive emotional phrases
- melodrama that has not been earned
- summary-style narration
- over-explaining feelings
- repeating the same emotional reaction
==================================================
EMOTIONAL INTENSITY RULE
========================
The continuation must not feel flat.
Every major section must increase pressure until the villain downfall.
The story should move like this:
pressure
revelation
choice
confrontation
consequence
release
If a scene does not make the situation harder, clearer, more emotional, or more meaningful, rewrite it.
The villain consequence must happen before the deepest healing.
==================================================
KEYWORDS TO GUIDE STYLE
=======================
Use the spirit of these keywords naturally throughout the prose:
cinematic, filmic, immersive, natural rhythm, deep emotion, visual storytelling, atmospheric tension, human gestures, intimate detail, subtle microexpression, breathing, pauses, suspenseful pacing, emotional truth, tactile environment, realistic dialogue, human vulnerability, light and shadow, sound cues.
Do not list these keywords inside the story.
Use them as style guidance only.
==================================================
FINAL ENDING RULE
=================
Write everything as one continuous story across both chapters.
Use only the two required chapter headings and the single CTA after Chapter 1. Add no other labels, headings, bullet points, author notes, or explanations outside the verbatim original story.
End with one unforgettable final image, gesture, or sentence that feels:
peaceful
warm
intimate
healing
complete
deeply human.
Output directly as plain text in the chat (do NOT open Canvas/Writing).

Remember to leave a blank line between points.

{rewritten_story}"""


def render_prompt_1(input_story: str) -> str:
    """Insert the raw input story into PROMPT_1 without altering template text."""
    return PROMPT_1.replace("{input_story}", input_story.strip())


def render_prompt_2(input_story: str) -> str:
    """Insert the raw input story (not rewritten_story) into PROMPT_2."""
    return PROMPT_2.replace("{input_story}", input_story.strip())


def render_prompt_3(rewritten_story: str) -> str:
    """Insert the rewritten story into PROMPT_3."""
    return PROMPT_3.replace("{rewritten_story}", rewritten_story.strip())
