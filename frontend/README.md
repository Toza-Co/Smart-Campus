# Smart Campus — frontend

React 19 + Vite, React Router (data router), SCSS. Talks to the FastAPI backend in `../backend`.

```bash
npm ci
npm run dev      # http://localhost:5173
npm run lint
npm run build    # production build in dist/
npm run preview
```

The API address comes from `VITE_API_BASE_URL` (default `http://localhost:8000`). Requests go to
`${VITE_API_BASE_URL}/api/v1`. With Docker Compose the app is served on port 3000 (see the root README).

### Trying it on a phone

Start the dev server with `npm run dev -- --host` and open the "Network" address it prints from a
phone on the same Wi-Fi (the backend must be running on the computer). On that address the app sends
API calls to the dev server, which forwards `/api` to the backend, so the phone never needs to reach
`localhost:8000` and no CORS change is needed. The forward goes to `http://localhost:8000`, or to the
`backend` service inside Docker Compose; set `API_PROXY_TARGET` to point it elsewhere. If the computer
asks whether Node.js may accept network connections, allow it on private networks.

## Sign-in

Temporary student-ID sign-in (backend `AUTH_MODE=dev`): `/` is the public landing page, while
signed-out visitors on protected pages (`/academic-companion/*`, `/profile`) are sent to `/login`
and returned to the page they asked for. `/login` checks the 9-digit ID with `POST /auth/demo-login`,
and every request then carries it in the `X-Student-Id` header (`src/services/api.js`, also used by
the chat).

## Structure

| Path | What it is |
|---|---|
| `src/app/router.jsx` | All routes. Each route sets its tab title in `handle.title`. Academic Companion pages are lazy-loaded. |
| `src/components/layout/` | `AppLayout` (skip link, page title, loading bar), `Navbar`, `Footer`, `RouteError` (shown when a page fails to load or crashes; the navigation stays usable). |
| `src/components/ui/` | `Button`, `Card`, `Modal` (focus moves in and back out, Tab stays inside), `LoadingSpinner`. |
| `src/context/AuthContext.jsx` | Signed-in student (`login`, `logout`, `studentId`). |
| `src/services/api.js` | `apiRequest`, `ApiError`, identity headers. |
| `src/features/academic-companion/` | Dashboard, assistant chat, course planning, internships, deadlines, regulations, documents. |
| `src/styles/` | Global styles, layout, home page, theme, phone layout (`mobile.scss`), and the SCSS variables (colours, radii). |
| `src/theme/` | Light / dark theme (`theme.js`) and the navbar switch (`ThemeToggle.jsx`). |
| `src/robot/` | The 3D NU Assistant robot (see below). |
| `tools/autoDarkColors.js` | Build step that gives every stylesheet colour a dark-mode counterpart. |

## Assistant chat

`services/assistantApi.js` posts to `/api/v1/chat` and reads either a Server-Sent Events stream or one
JSON object. `hooks/useAssistant.js` keeps the conversation: starting a new conversation, opening an
earlier one or leaving the page stops a reply that is still arriving, so it never lands in another chat.

Replies are written in light Markdown (bold, italics, `code`, lists, headings) with citation markers
like `[1]`. `components/MessageText.jsx` turns that into React elements (never raw HTML), links each
marker to its source chip, and marks every paragraph `dir="auto"` so Arabic reads right-to-left.
Styles live in `features/academic-companion/styles/chat.scss`: a conversation list beside a centred
reading column on desktop, and a full-screen chat with the list in a drawer on phones (≤760px).

## Light and dark theme

The first visit follows the device's setting; the switch in the navbar overrides it and is remembered
(`localStorage`, key `smartcampus.theme`). A small script in `index.html` applies the theme before the page
draws, so it never flashes the wrong one.

Write styles for the light theme as usual. At build time `tools/autoDarkColors.js` turns every colour into
`light-dark(<light>, <dark>)`: light backgrounds and borders become dark navy surfaces, dark text becomes
light, and brand colours and the dark hero gradients stay. To fine-tune:

- keep a colour exactly as written in both themes: put `/* theme: keep */` right after the declaration's `;`
- set a specific dark value: write an override under `:root[data-theme="dark"]` (see `src/styles/theme.scss`)

Colours given as JSX props (SVG `stroke`, chart colours) are not converted; prefer a CSS class.

## The robot

`src/robot/RobotCompanion.jsx` (mounted once in `AppLayout`) keeps one robot for the whole visit. It hovers in
the home page hero (the `data-robot-slot` box in `pages/Home.jsx`; drag sideways to spin it, click to wave),
flies to a corner dock on the Academic Companion pages (click it to open the AI Assistant), and flies away on
other pages and on the assistant page.

| File | Role |
|---|---|
| `quality.js` | Picks a tier from the device. No Three.js import. |
| `RobotStage.jsx` | Renderer and frame loop; lazy-loaded with Three.js (about 140 kB gzipped) only when a page shows the robot. |
| `robotModel.js` | The robot, built from simple shapes (no model files), and its animation. |
| `public/images/robot.webp` | Still picture used while the 3D loads and on the `static` tier. |

| Tier | When | Pixel ratio cap | Frame cap |
|---|---|---|---|
| high | desktop, 1200px and up | 1.75 | 60 |
| medium | tablets, small laptops | 1.35 | 60 |
| low | phones | 1.25 | 30, no sparks |
| static | reduced motion, data saver, no fast WebGL2, 2 cores or 2 GB or less | – | still picture, Three.js never downloaded |

Force a tier while testing: add `?robot=high` (or `medium`, `low`, `static`) to the URL. If you change the
model, re-render `robot.webp` from it (transparent background, 480×480).

## Sample data

Course planning, deadlines and parts of the dashboard still use the sample data in
`src/features/academic-companion/data/`, and are labelled as sample data in the interface.
