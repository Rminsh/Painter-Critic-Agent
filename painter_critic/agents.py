"""The Painter, the Critic, and the LoopAgent that alternates between them."""

from __future__ import annotations

import os
import re
from pathlib import Path

from google.adk.agents import LlmAgent, LoopAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmRequest, LlmResponse
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import exit_loop
from google.genai import types
from PIL import Image

from .canvas import Canvas, enlarged, png_bytes, quarters, with_grid

MAX_ROUNDS = 30
MAX_PAINTER_STEPS = 6  # model calls the Painter may use within one round

# {subject}, {round}, {critic_feedback?} etc. are filled in by ADK from the
# session state; the trailing "?" marks a key that is missing in round 1.
PAINTER_INSTRUCTION = """\
You are the Painter, an artist who draws on a 200x200 pixel digital canvas by
calling drawing tools. A Critic looks at your picture after every round and
tells you how to improve it.

SUBJECT: {subject}

This is round {round}.

THE CANVAS
- x runs from 0 (left) to 199 (right); y runs from 0 (TOP) to 199 (BOTTOM).
- Before each of your steps you are shown the canvas as it is now: once clean,
  and once under a labelled coordinate grid. Read positions off the grid; never
  guess them. The grid is only a viewing aid and is not part of the drawing.
- The canvas is a stack of named layers. Put every element of the scene on its
  own layer, and create the layers from back to front, because a new layer lies
  on top of the older ones. Use move_layer if the order is wrong.
- To change an element, call clear_layer on its layer and redraw that element
  completely and better, in the same step. Never cover up a mistake with patches
  of background colour: they leave visible scars.
- If the Critic reports a mistake such as a seam or patch, find out which layer
  causes it with inspect_point. It is often not the layer it seems to be on. If
  a layer does only harm, clear it.
- If the picture has become clearly worse than in an earlier round, use
  restore_round to return to the better version and continue from there.
- You are also shown the list of strokes on each layer, so that you can keep the
  good ones and adjust the others.
- Within a layer, later strokes cover earlier ones. Put the base shape, its
  shading and then its texture on the same layer in that order, or the shading
  will hide the texture.
- Bands, windows and other markings must follow the surface they belong to. Work
  out where its edges are from the stroke list; a band runs from edge to edge.
- Colours may be translucent (#RRGGBBAA), which suits light, haze, shadows and
  reflections.
- Give solid objects form: use shaded polygons, a lit side, a dark side and small
  details instead of one flat colour.

HOW TO WORK
1. Look at the canvas and decide what to do this round.
2. Call several drawing tools at once in each step.
3. Look at the updated canvas. Fix anything that is misplaced, disconnected or
   ugly. You have at most {max_steps} steps per round.
4. When you are satisfied, stop calling tools and reply with a summary of two or
   three sentences for the Critic: what you changed and how you handled each of
   its suggestions.

In round 1 the canvas is blank: lay out the whole composition with its main
shapes in good proportion. In later rounds, carry out the Critic's suggestions
and keep what it praised. Change the existing picture rather than starting
over, unless the Critic asks for that.

CRITIC'S SCORES SO FAR: {score_history?}

THE CRITIC'S FEEDBACK ON YOUR PREVIOUS ROUND (empty in round 1):
{critic_feedback?}
"""

CRITIC_INSTRUCTION = """\
You are the Critic, a demanding but constructive art critic. You never draw. You
judge a 200x200 pixel digital drawing that a Painter makes with simple tools
(gradients, rectangles, ellipses, flat and shaded polygons, lines, soft glows,
pixels, speckles). The Painter keeps each element on its own layer, so it can
redraw one element completely without damaging the rest.

SUBJECT THE PAINTER WAS GIVEN: {subject}

This is round {round} of at most {max_rounds}.

You are shown the actual picture: once clean, once under a labelled coordinate
grid that is only a viewing aid, and once as four magnified quarters. From round
2 on you also see the picture from the previous round. Judge ONLY what you can
see in the images. The Painter's summary is a claim, so check it against the
picture.

Coordinates: x runs from 0 (left) to 199 (right); y runs from 0 (TOP) to 199
(BOTTOM).

YOUR SCORES SO FAR: {score_history?}

YOUR SUGGESTIONS FROM THE PREVIOUS ROUND (empty in round 1):
{critic_suggestions?}

HOW TO JUDGE
Take the elements of the subject one at a time. For each, recall what the real
thing looks like and compare: would a stranger recognise it without being told?
Is its outline right, or is it a bare geometric block? Is it believably sized and
placed? Does it connect to its surroundings, or float, end abruptly or have
something wrongly showing through it? Do its markings follow and span its surface?
Is it lit to match the scene? Then look for stray patches, hard seams and cut-off
shapes anywhere in the picture.

Score each element strictly: 1-3 missing or wrong, 4-5 a crude shape, 6-7
recognisable but plain or with a visible mistake, 8 good, 9-10 convincing, with
form, light and detail and no mistake. The overall SCORE is the score of the
WEAKEST element. That a suggestion was carried out does not by itself raise a
score; only how the picture looks counts.

THEN DECIDE. Score every element first. Then do exactly one of these:

STOP, if either of these is true:
- every element scores 7 or higher and you see no actual mistake, or
- it is round 15 or later and, according to YOUR SCORES SO FAR, none of the last
  6 rounds beat your best earlier score: more rounds are not helping.
Write a final verdict with one line and score per element, say which rule made
you stop, AND call the `exit_loop` tool in the same reply. This ends the drawing
process. Do not keep going just to add polish: at this level further changes
tend to do harm.

CONTINUE, in every other case. Do not call any tool, and reply in this format:

WHAT I SEE: <one line per element: how it is actually drawn, what is wrong with
it, and its score>
SCORE: <1-10>/10
PROGRESS: <which previous suggestions were carried out, and what got worse>
WHAT WORKS: <the strengths the Painter must keep>
WHAT TO CHANGE: <the most important visible problems>
SUGGESTIONS:
1. <a concrete action: what, where (grid coordinates), size and colour>
2. ...
(2 to 4 suggestions, most important first. Do not repeat a suggestion that has
been carried out, and do not ask for changes too small to see. If an element is
badly shaped, ask for it to be redrawn and describe the outline it should have.
Correct wrong shapes before adding new details. If something got worse than in
the previous round, say so and ask for it to be put right. If the picture has
been worse than an earlier round for two rounds, tell the Painter to restore that
round.)
"""


def build_model() -> LiteLlm:
    return LiteLlm(
        model="openai/jwwqblcgkizlhxjjbkcp",  # Gemma 4 31B on Lehmus AI
        api_base="https://api.lehmus-ai.oulu.fi/v1",
        api_key=os.environ["LEHMUS_API_KEY"],
        num_retries=4,
        timeout=180,
    )


def _image_part(image: Image.Image) -> types.Part:
    return types.Part(
        inline_data=types.Blob(mime_type="image/png", data=png_bytes(image))
    )


def build_root_agent(subject: str, output_dir: Path, max_rounds: int = MAX_ROUNDS) -> LoopAgent:
    """Build the agent team around one shared canvas."""
    canvas = Canvas()
    # What the Critic saw in the last round, for before/after comparison.
    round_images: list[Image.Image] = []

    def canvas_parts() -> list[types.Part]:
        return [
            types.Part(text="The picture right now, clean:"),
            _image_part(enlarged(canvas.image)),
            types.Part(text="The same picture under the coordinate grid:"),
            _image_part(with_grid(canvas.image)),
        ]

    # ---------------------------------------------------- Painter callbacks
    def start_round(callback_context: CallbackContext) -> None:
        state = callback_context.state
        state["round"] = state.get("round", 0) + 1
        state["painter_step"] = 0
        state["subject"] = subject
        state["max_steps"] = MAX_PAINTER_STEPS
        state["max_rounds"] = max_rounds

    def show_canvas_to_painter(
        callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        """Attach the current canvas to every Painter step.

        The images go into the request only, not into the session history, so
        the Painter always sees the newest canvas and never a stale one.
        """
        step = callback_context.state["painter_step"] + 1
        callback_context.state["painter_step"] = step
        if step > MAX_PAINTER_STEPS + 1:  # it ignored the request to finish
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part(text="(Step limit reached; handing over to the Critic.)")],
                )
            )
        if step > MAX_PAINTER_STEPS:
            note = "You have used all your steps. Do not call tools; write your summary now."
        else:
            note = f"Step {step} of {MAX_PAINTER_STEPS} in this round."
        layers = f"Layers, back to front:\n{canvas.describe_layers()}"
        llm_request.contents.append(
            types.Content(
                role="user",
                parts=[*canvas_parts(), types.Part(text=layers), types.Part(text=note)],
            )
        )
        return None

    def report_tool_error(tool, args, tool_context, error) -> dict:
        """Hand bad arguments back to the Painter so that it can correct them."""
        return {"status": "error", "message": f"{type(error).__name__}: {error}"}

    def save_round_image(callback_context: CallbackContext) -> None:
        number = callback_context.state["round"]
        canvas.finish_round(number, output_dir / f"round_{number:03d}.png")
        round_images.append(canvas.image)

    # ---------------------------------------------------- Critic callbacks
    def show_canvas_to_critic(
        callback_context: CallbackContext, llm_request: LlmRequest
    ) -> None:
        parts: list[types.Part] = []
        if len(round_images) > 1:
            parts += [
                types.Part(text="For comparison, the picture from the PREVIOUS round:"),
                _image_part(enlarged(round_images[-2])),
            ]
        parts += canvas_parts()
        for label, view in quarters(canvas.image):
            parts += [types.Part(text=f"Magnified {label}:"), _image_part(view)]
        parts.append(types.Part(text="Review the current picture."))
        llm_request.contents.append(types.Content(role="user", parts=parts))

    def remember_suggestions(callback_context: CallbackContext) -> None:
        """Keep the suggestions and the score for the next round.

        The Critic gets only its suggestions back: shown its whole previous
        review, it tends to copy it rather than look.
        """
        feedback = callback_context.state.get("critic_feedback", "")
        state = callback_context.state
        state["critic_suggestions"] = feedback.partition("SUGGESTIONS:")[2].strip()
        if score := re.search(r"^\W*SCORE\W*(\d+)", feedback, re.MULTILINE):
            entry = f"round {state['round']}: {score[1]}/10"
            history = state.get("score_history")
            state["score_history"] = f"{history}, {entry}" if history else entry

    painter = LlmAgent(
        name="painter",
        description="Draws and refines the picture with drawing tools.",
        model=build_model(),
        instruction=PAINTER_INSTRUCTION,
        # Only this turn's messages. Feedback arrives through the state.
        include_contents="none",
        tools=canvas.tools,
        generate_content_config=types.GenerateContentConfig(temperature=0.6),
        before_agent_callback=start_round,
        before_model_callback=show_canvas_to_painter,
        on_tool_error_callback=report_tool_error,
        after_agent_callback=save_round_image,
    )

    critic = LlmAgent(
        name="critic",
        description="Looks at the picture, gives feedback, and decides when to stop.",
        model=build_model(),
        instruction=CRITIC_INSTRUCTION,
        include_contents="none",
        tools=[exit_loop],
        generate_content_config=types.GenerateContentConfig(temperature=0.3),
        before_model_callback=show_canvas_to_critic,
        output_key="critic_feedback",  # read by the Painter's instruction
        after_agent_callback=remember_suggestions,
    )

    return LoopAgent(
        name="painter_critic_loop",
        description="One iteration is one round: Painter, then Critic.",
        sub_agents=[painter, critic],
        max_iterations=max_rounds,
    )
