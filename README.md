# Painter-Critic Agent

Two agents built with Google's Agent Development Kit (ADK 2.14.1) make a drawing
together. The **Painter** draws on a 200x200 canvas with tools. The **Critic**
looks at the picture and gives feedback, or stops the process. Both use Gemma 4
31B on Lehmus AI through ADK's LiteLLM integration.

![All 30 rounds](progress.png)

## Subject prompt

> A white lighthouse with red stripes on a rocky cliff by the sea at sunset. Its
> lamp glows and casts a beam of light across the sky. The low sun is reflected in
> the water, and a small sailboat sails in the distance.

It has several separate elements, so there is something to improve each round, and
they depend on each other (the tower stands on the cliff, the sun is mirrored in
the sea), so there are real mistakes for the Critic to find.

## How to run

Requires Python 3.11 or newer and the University network or VPN.

```bash
python3 -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                   # then put your Lehmus API key in .env
python main.py
```

Options:

```bash
python main.py --max-rounds 3                      # a quick try
python main.py --subject "A red apple on a table"  # another subject
python main.py --output my_folder                  # default: new_run
```

A round took about 1.5 to 3 minutes, so all 30 rounds took about an hour and a
half. A new run replaces the `round_*.png` files in its output folder.

## Files

| Path | Content |
|---|---|
| `main.py` | Command line, starts the runner once, writes the log |
| `painter_critic/agents.py` | Both agents, their instructions and callbacks, the `LoopAgent` |
| `painter_critic/canvas.py` | The canvas, the drawing tools, the views shown to the agents |
| `output/` | **The submitted run**: `round_001.png` to `round_030.png` and `conversation_log.md` |
| `earlier_run/` | A full run of the previous version, kept for comparison (see Observations) |

## Design

### Pattern: generator-critic in a loop

```
LoopAgent (max_iterations=30)          one iteration = one round
 ├─ painter  LlmAgent, drawing tools   → round_NNN.png
 └─ critic   LlmAgent, exit_loop tool  → feedback, or stop
```

Drawing well in one attempt is hard for a language model, but judging a finished
picture is easier. That suits an iterative generator-critic pattern. Separate
agents keep the roles clean: the Critic cannot draw, and the Painter cannot decide
that it is finished.

`LoopAgent` does all the orchestration. `main.py` calls the runner once, and its
`async for` only reads the events of that one invocation. The loop ends when the
Critic calls ADK's built-in `exit_loop` tool, or after 30 iterations.

### How the agents see

A `before_model_callback` adds the rendered canvas to the model request as PNG
image parts (`types.Part` with `inline_data`).

- **The Painter** sees the canvas before every step, so it can also check its own
  work within a round. It gets a clean view and one under a labelled coordinate
  grid, so that it can read positions instead of guessing them.
- **The Critic** sees the same two views, four magnified quarters for details, and
  the previous round's picture for comparison.

Images go into the request only, not into the session history. The agents never
see an outdated canvas, and the context does not grow over 30 rounds.

### How feedback travels

The Critic's reply is stored in the session state (`output_key="critic_feedback"`)
and inserted into the Painter's instruction in the next round. The Painter's
summary reaches the Critic through the conversation. Both agents use
`include_contents="none"`, so they see only the current turn plus what the state
passes on. The Critic gets back only its own suggestions and scores, because when
it saw its whole previous review it copied it instead of looking again.

### Tools

| Tools | Purpose |
|---|---|
| `draw_gradient`, `draw_rectangle`, `draw_ellipse`, `draw_polygon`, `draw_line` | Basic shapes, many pixels per call |
| `draw_shaded_polygon`, `draw_glow` | Round surfaces, fading light, glow |
| `draw_pixels`, `draw_speckles` | Fine details and texture |
| `clear_layer`, `move_layer` | Redraw one element, or change what lies in front |
| `inspect_point`, `restore_round` | Find the layer behind a mistake, go back to an earlier round |

**Layers** are the most important choice. In a first trial on a flat canvas, the
Painter could only cover mistakes with patches of background colour, and each
correction left a visible scar. Now each element is on its own transparent layer
and can be redrawn cleanly. The saved PNG is all layers flattened.

### Other decisions

- **Scoring:** the Critic scores every element, and the total is the weakest one.
  With a looser instruction it gave 10/10 and stopped in round 4, although the
  picture still had obvious mistakes.
- **Robustness:** a wrong tool call is returned to the Painter as a message
  (`on_tool_error_callback`) instead of ending the run. The Painter has at most six
  steps per round, and failed API requests are retried.

## Observations

The submitted run used all 30 rounds; the Critic never stopped it. The images are
unedited.

**What went well**

- The picture clearly improved over the first half. Round 1 has a flat block as a
  cliff, a sun with a grey wedge under it, and a boat made of two triangles. By
  round 15 the cliff has facets and a jagged outline, the sun sets behind the
  horizon with a shimmering reflection, the tower tapers and is shaded, and the boat
  has a mast and hull. The Critic's average score rose from 3.2 (rounds 1-10) to 5.4
  (rounds 11-20).
- The Painter acted on most feedback, and the Critic often noticed when the
  Painter's summary claimed something the picture did not show.
- The composition stayed stable, and elements could be redrawn without harming
  others.

**What went wrong**

- **More rounds did not always help.** The best score was 7/10 in round 15. The
  average for rounds 21-30 was 5.2. Later rounds added a stronger beam and warmer
  light, but also damage: stray brown lines on the cliff, a sun that almost
  disappears in its own glow, and stripes that no longer reach the edges of the
  tower. In my opinion round 15 is better than round 30.
- **Mistakes were repaired in the wrong place.** In round 5 the Painter redrew the
  sea from y=135, but the sky ended at y=130, so the white canvas showed through as
  a bright line. The Critic complained every round, yet called it a line to be
  removed, not a gap to be filled. It was only fully gone in round 10.
- **The recovery tools were never used.** `inspect_point` and `restore_round` were
  added because of a similar problem in `earlier_run/`: a strip painted over the
  horizon in round 7 cut through the cliff, and the Painter kept redrawing the cliff
  instead. The Painter did not call either tool once in the submitted run. Offering
  a tool and mentioning it in the instruction was not enough.
- **The Critic's eye is limited and its scores are noisy.** It missed the narrow
  stripes at the end and called shading invisible that is there. Its scores can
  change by two points between similar pictures.
- **It sometimes asked for unhelpful things,** such as a reflection of the light
  beam in the sea, which led to odd pale patches in rounds 26-28.
- The Painter forgot the `layer` argument in 28 of its 676 tool calls. It
  corrected these after the error message.

**Comparison with the earlier version.** `earlier_run/` was made before
`inspect_point`, `restore_round`, the score history and the revised stop rule. It
ended with higher scores (8/10 in round 30, against 5/10). With one run of each,
and a noisy judge, this does not show which version is better. It does show that
the changes brought no clear improvement.

**What I would try next:** keep the best-scored round and return to it
automatically after a drop, and let the Critic compare two pictures directly
instead of giving absolute scores.
