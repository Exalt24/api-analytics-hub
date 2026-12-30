"use client";

import Link from "next/link";

/** A page that broke says so in one sentence and offers the way on. The error itself is logged by Next.js, never shown. */
export default function ErrorPage({ retry }: { error: Error; retry: () => void }) {
  return (
    <main>
      <h1>Something went wrong</h1>
      <p className="error" role="alert">
        This page could not be shown. What you saved is kept.
      </p>
      <p className="actions">
        <button type="button" className="primary" onClick={() => retry()}>
          Try again
        </button>
        <Link href="/" className="linkish">
          Back to the dashboard
        </Link>
      </p>
    </main>
  );
}
