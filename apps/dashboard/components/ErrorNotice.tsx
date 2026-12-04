"use client";

import { type FormEvent, useState } from "react";

import { api, ApiError } from "@/lib/api";

/** Shows an error; for a missing sign-in, asks for the access token and then calls `retry`. */
export function ErrorNotice({ error, retry }: { error: ApiError | string | null; retry?: () => void }) {
  if (!error) return null;
  if (error instanceof ApiError && error.status === 401) return <SignIn done={retry} />;
  return (
    <p className="notice error" role="alert">
      {error instanceof ApiError ? error.message : error}
    </p>
  );
}

export function SignIn({ done }: { done?: () => void }) {
  const [token, setToken] = useState("");
  const [failure, setFailure] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    try {
      await api.signIn(token);
      setFailure("");
      done?.();
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : "Sign-in failed.");
    }
  }

  return (
    <form className="card sign-in" onSubmit={submit}>
      <h2>Sign in</h2>
      <p className="muted">This Vinxa server is shared on the network. Enter its access token.</p>
      <label>
        Access token
        <input type="password" autoComplete="current-password" value={token} onChange={(e) => setToken(e.target.value)} />
      </label>
      <button className="primary" disabled={!token}>
        Sign in
      </button>
      {failure && (
        <p className="error" role="alert">
          {failure}
        </p>
      )}
    </form>
  );
}
