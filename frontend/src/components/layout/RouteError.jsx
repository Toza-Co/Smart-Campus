import { isRouteErrorResponse, Link, useRouteError } from "react-router-dom";

/** A page that is missing or a stale download after a new deploy. */
function describe(error) {
  if (isRouteErrorResponse(error) && error.status === 404) {
    return {
      title: "Page not found",
      text: "The page you requested does not exist.",
    };
  }
  if (/dynamically imported module|Importing a module script failed/i.test(error?.message || "")) {
    return {
      title: "A new version is available",
      text: "This page was updated since you opened the site. Reload to get the latest version.",
    };
  }
  return {
    title: "Something went wrong",
    text: "This page ran into a problem. Reloading usually fixes it.",
  };
}

/**
 * Shown in place of a page that fails to load or render, so one broken page
 * does not take down the whole app. The navigation bar stays usable.
 */
export default function RouteError() {
  const error = useRouteError();
  const { title, text } = describe(error);

  if (import.meta.env.DEV) console.error(error);

  return (
    <div className="not-found" role="alert">
      <h2>{title}</h2>
      <p>{text}</p>

      <div className="route-error__actions">
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => window.location.reload()}
        >
          Reload page
        </button>
        <Link className="btn btn-outline" to="/">
          Back to Home
        </Link>
      </div>
    </div>
  );
}
