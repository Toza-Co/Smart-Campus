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

## Sign-in

Temporary student-ID sign-in (backend `AUTH_MODE=dev`): `/login` checks the 9-digit ID with
`POST /auth/demo-login`, and every request then carries it in the `X-Student-Id` header
(`src/services/api.js`, also used by the chat). Signed-out visitors on protected pages are sent to
`/login` and returned to the page they asked for.

## Structure

| Path | What it is |
|---|---|
| `src/app/router.jsx` | All routes. Each route sets its tab title in `handle.title`. Academic Companion pages are lazy-loaded. |
| `src/components/layout/` | `AppLayout` (skip link, page title, loading bar), `Navbar`, `Footer`, `RouteError` (shown when a page fails to load or crashes; the navigation stays usable). |
| `src/components/ui/` | `Button`, `Card`, `Modal` (focus moves in and back out, Tab stays inside), `LoadingSpinner`. |
| `src/context/AuthContext.jsx` | Signed-in student (`login`, `logout`, `studentId`). |
| `src/services/api.js` | `apiRequest`, `ApiError`, identity headers. |
| `src/features/academic-companion/` | Dashboard, assistant chat, course planning, internships, deadlines, regulations, documents. |
| `src/features/feature-2/` | Placeholder for the next team feature. |
| `src/styles/` | Global styles, layout and the SCSS variables (colours, radii). |

## Assistant chat

`services/assistantApi.js` posts to `/api/v1/chat` and reads either a Server-Sent Events stream or one
JSON object. `hooks/useAssistant.js` keeps the conversation: starting a new conversation, opening an
earlier one or leaving the page stops a reply that is still arriving, so it never lands in another chat.

## Sample data

Course planning, deadlines and parts of the dashboard still use the sample data in
`src/features/academic-companion/data/`, and are labelled as sample data in the interface.
