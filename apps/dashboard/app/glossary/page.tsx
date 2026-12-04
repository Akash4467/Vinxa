"use client";

import { type FormEvent, useState } from "react";

import { ErrorNotice } from "@/components/ErrorNotice";
import { api, ApiError } from "@/lib/api";
import type { VocabularyCategory } from "@/lib/types";
import { useLoad } from "@/lib/useLoad";

const CATEGORIES: VocabularyCategory[] = ["company", "product", "technical", "acronym", "domain"];

export default function GlossaryPage() {
  const terms = useLoad(() => api.terms(), "terms");
  const [term, setTerm] = useState("");
  const [category, setCategory] = useState<VocabularyCategory>("product");
  const [variants, setVariants] = useState("");
  const [error, setError] = useState<ApiError | null>(null);

  async function act(action: () => Promise<unknown>) {
    setError(null);
    try {
      await action();
      await terms.reload();
      return true;
    } catch (caught) {
      setError(caught instanceof ApiError ? caught : new ApiError("Something went wrong.", 0));
      return false;
    }
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    const list = variants.split(",").map((v) => v.trim()).filter(Boolean);
    if (await act(() => api.addTerm({ term: term.trim(), category, variants: list }))) {
      setTerm("");
      setVariants("");
    }
  }

  return (
    <div className="stack">
      <section className="card">
        <h1>Glossary</h1>
        <p className="muted">
          Names and terms the transcriber should expect. Each term is suggested to the speech model, and
          listed misrecognitions are replaced in the cleaned-up transcript; the original words are kept.
          Applies to meetings processed from now on; use “Process again” for older ones.
        </p>
        <form className="glossary-form" onSubmit={(e) => void add(e)}>
          <label>
            Term
            <input value={term} maxLength={100} required onChange={(e) => setTerm(e.target.value)} />
          </label>
          <label>
            Category
            <select value={category} onChange={(e) => setCategory(e.target.value as VocabularyCategory)}>
              {CATEGORIES.map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
          </label>
          <label>
            Heard as (comma separated)
            <input value={variants} placeholder="vinksa, vin xa" onChange={(e) => setVariants(e.target.value)} />
          </label>
          <button className="primary" disabled={!term.trim()}>
            Add
          </button>
        </form>
        <ErrorNotice error={error ?? terms.error} />
      </section>

      <section className="card">
        {terms.data === undefined && !terms.error && <p className="muted">Loading…</p>}
        {terms.data?.length === 0 && <p className="muted">No terms yet.</p>}
        {!!terms.data?.length && (
          <ul className="meeting-list" aria-label="Terms">
            {terms.data.map((item) => (
              <li key={item.id} className="term-row">
                <strong>{item.term}</strong>
                <span className="chip">{item.category}</span>
                <span className="muted small">{item.variants.join(", ")}</span>
                <button className="small danger" aria-label={`Remove ${item.term}`} onClick={() => void act(() => api.removeTerm(item.id))}>
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
