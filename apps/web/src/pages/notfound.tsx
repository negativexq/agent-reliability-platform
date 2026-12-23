import { isRouteErrorResponse, Link, useLocation, useRouteError } from "react-router-dom";
import { CompassIcon as Compass, WarningIcon as Warning } from "@phosphor-icons/react";
import { type ReactNode, useEffect } from "react";
import { pageTitle } from "../components/ui";

function Centered({ icon, title, children, actions }: { icon: ReactNode; title: string; children: ReactNode; actions: ReactNode }) {
  useEffect(() => pageTitle(title), [title]);
  return (
    <div className="flex min-h-[60vh] flex-col items-center justify-center px-6 text-center">
      <span className="mb-4 grid h-11 w-11 place-items-center rounded-xl border border-line bg-subtle text-faint">{icon}</span>
      <h1 className="text-lg font-semibold">{title}</h1>
      <div className="mt-1.5 max-w-md text-[13.5px] text-muted">{children}</div>
      <div className="mt-5 flex flex-wrap justify-center gap-2">{actions}</div>
    </div>
  );
}

const linkBtn = "inline-flex h-8 items-center rounded-lg border px-3 text-[13px] font-medium";

/** Shown for any URL that matches no page. */
export function NotFoundPage() {
  const { pathname } = useLocation();
  return (
    <Centered
      icon={<Compass size={20} />}
      title="Page not found"
      actions={<Link to="/" className={`${linkBtn} border-brand bg-brand text-brand-fg hover:opacity-90`}>Go to overview</Link>}
    >
      Nothing lives at <span className="mono break-all text-fg">{pathname}</span>. The link may be old, or the item may have been removed.
    </Centered>
  );
}

/** Shown inside the app frame when a page fails to render, so navigation stays usable. */
export function RouteError() {
  const err = useRouteError();
  if (isRouteErrorResponse(err) && err.status === 404) return <NotFoundPage />;
  const message = err instanceof Error ? err.message : isRouteErrorResponse(err) ? `${err.status} ${err.statusText}` : String(err);
  return (
    <Centered
      icon={<Warning size={20} />}
      title="This page failed to load"
      actions={
        <>
          <button onClick={() => location.reload()} className={`${linkBtn} border-brand bg-brand text-brand-fg hover:opacity-90`}>Reload page</button>
          <Link to="/" className={`${linkBtn} border-line bg-panel hover:bg-subtle`}>Go to overview</Link>
        </>
      }
    >
      Something went wrong while showing this page. Reloading usually fixes it.
      <details className="mt-3 text-left text-xs text-faint">
        <summary className="cursor-pointer text-center">Technical details</summary>
        <pre className="mono mt-2 overflow-x-auto rounded-md bg-subtle p-2 whitespace-pre-wrap">{message}</pre>
      </details>
    </Centered>
  );
}
