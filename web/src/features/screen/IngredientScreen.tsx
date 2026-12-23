import { createContext, useContext, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import '../../styles/screen.css';
import '../../styles/papers.css';
import { errorMessage, unwrap } from '../../lib/api';
import { supabase } from '../../lib/supabase';
import { formatDate, formatDateTime, formatNumber } from '../../lib/format';
import { DOC_TYPE_LABEL, languageName } from '../../lib/labels';
import { safeHref } from '../../lib/safeHref';
import { Button } from '../../ui/Button';
import { Country } from '../../ui/Flag';
import { Input } from '../../ui/Input';
import { Empty, ErrorNote, Loading, Notice } from '../../ui/States';
import { Tag } from '../../ui/Tag';
import { PageHead, SectionHead } from '../../ui/Text';
import { cx } from '../../ui/cx';
import { listsItems, offReason, pageStatus, sourceLabels, type PageKind } from '../sources/horizontal';
import { useLiteratureSearch } from '../literature/useLiteratureSearch';
import { answerText, countryAnswers, readsText, summaryLine, toCheckByHand, type CountryAnswer } from './answers';
import { DecisionButtons } from './DecisionButtons';
import { ClinicalTrials } from './ClinicalTrials';
import { CodedReactions } from './CodedReactions';
import { FaersReports } from './FaersReports';
import { LabelChanges } from './LabelChanges';
import { LiteratureRefsTable } from './LiteratureRefsTable';
import { distinctWords } from './words';
import { PAPER_PAGE, screenKey, useIngredientScreen, useMorePapers } from './queries';
import { caseReportLabel, dueLine, mlmLabel, openAccessTag, orderPapers, withPaperDecision } from './papers';
import { paperStateKey, useMlmMonitored, usePaperStates } from './paperState';
import { PRESETS, cairoDayOf, presetDays, rangeError, rangeFromSearch, rangeLabel, type DayRange } from './range';
import { ReadEmail } from './ReadEmail';
import { OpenCase } from '../cases/OpenCase';
import { classesLine, relationTag } from './relation';
import type {
  Decision,
  Findings,
  IngredientScreenData,
  Mention,
  Paper,
  PaperPage,
  PaperState,
  ScreenIngredient,
  ScreenLiterature,
} from './types';

const PAGE_KIND: Record<PageKind, string> = {
  database: 'Drug database',
  dhpc: 'DHPC',
  safety: 'Safety notifications',
};

const plural = (n: number, one: string, many: string) => `${formatNumber(n)} ${n === 1 ? one : many}`;

/**
 * True on the screen of an ingredient of the product watch lane (ingredient.lane = 'watch', migration 0117). Its
 * notices and papers take no pharmacovigilance decision (the database refuses one), so no decision is offered.
 */
const WatchLane = createContext(false);

function useWatchLane(id: string | undefined) {
  return useQuery({
    queryKey: ['ingredient-lane', id],
    enabled: Boolean(id),
    staleTime: 5 * 60_000,
    queryFn: async () =>
      (unwrap<{ lane: string } | null>(await supabase.from('ingredient').select('lane').eq('id', id ?? '').maybeSingle())
        ?.lane ?? 'pv') === 'watch',
  });
}

/** One active ingredient across every source, for the days she chooses (/ingredients/:id?from=&to=). */
export function IngredientScreen() {
  const { id } = useParams();
  const [search, setSearch] = useSearchParams();
  // One Cairo day per visit, so the presets do not move under her while she reads.
  const [today] = useState(() => cairoDayOf(new Date()));
  const range = rangeFromSearch(search, today);
  const screen = useIngredientScreen(id, range.from, range.to, true);
  const key = screenKey(id ?? '', range.from, range.to);
  const setRange = (from: string, to: string) => setSearch({ from, to });
  const ing = screen.data?.ingredient;
  const watch = useWatchLane(id).data === true;

  return (
    <div className="page scr">
      <PageHead
        eyebrow="Ingredient"
        title={ing?.inn_en ?? 'Ingredient'}
        lede={ing ? <IngredientLine ing={ing} /> : 'Every source, one ingredient: where it was mentioned in the days you choose.'}
        actions={
          <Link to="/ingredients" className="btn btn-secondary">
            All ingredients
          </Link>
        }
      />

      <RangeBar range={range} today={today} onChange={setRange} />

      {screen.isPending ? (
        <Loading label="Reading every source" />
      ) : screen.isError ? (
        <ErrorNote title="This ingredient could not be screened." error={screen.error} onRetry={() => void screen.refetch()} />
      ) : (
        <WatchLane.Provider value={watch}>
          {watch ? (
            <Notice tone="info">
              Product watch: this ingredient is not pharmacovigilance. It is in no daily or weekly report and its
              notices take no decision. Its notices and new studies go on Telegram only to the people subscribed
              to it by name.
            </Notice>
          ) : null}
          <Body data={screen.data} queryKey={key} from={range.from} to={range.to} />
        </WatchLane.Provider>
      )}
    </div>
  );
}

function IngredientLine({ ing }: { ing: ScreenIngredient }) {
  const parts = [
    ing.atc_code ? `ATC ${ing.atc_code}` : 'No ATC code',
    classesLine(ing.classes),
    `Looked for by ${plural(ing.names, 'name', 'names')} in ${plural(ing.name_languages, 'language', 'languages')}` +
      (ing.class_words
        ? ` and ${plural(ing.class_words, 'class word', 'class words')} in ${plural(ing.class_languages, 'language', 'languages')}`
        : ''),
  ].filter(Boolean);
  return <>{parts.join(' · ')}</>;
}

// ───────────────────────────── the days ─────────────────────────────

function RangeBar({ range, today, onChange }: { range: DayRange; today: string; onChange: (from: string, to: string) => void }) {
  return (
    <div className="scr-range" role="region" aria-label="The days on screen">
      <div className="scr-presets" role="group" aria-label="Choose the days">
        {PRESETS.map((p) => (
          <button
            key={p.key}
            type="button"
            className={cx('scr-preset', range.preset === p.key && 'is-on')}
            aria-pressed={range.preset === p.key}
            onClick={() => {
              const d = presetDays(p.key, today);
              onChange(d.from, d.to);
            }}
          >
            {p.label}
          </button>
        ))}
      </div>
      <CustomDays key={`${range.from}|${range.to}`} range={range} onChange={onChange} />
      <p className="scr-range-label">
        <strong>{rangeLabel(range.from, range.to)}</strong> · Cairo days, both included
      </p>
    </div>
  );
}

function CustomDays({ range, onChange }: { range: DayRange; onChange: (from: string, to: string) => void }) {
  const [from, setFrom] = useState(range.from);
  const [to, setTo] = useState(range.to);
  const problem = rangeError(from, to);
  const changed = from !== range.from || to !== range.to;
  return (
    <form
      className={cx('scr-custom', range.preset === 'custom' && 'is-on')}
      onSubmit={(e) => {
        e.preventDefault();
        if (!problem && changed) onChange(from, to);
      }}
    >
      <label className="scr-day">
        <span className="micro">From</span>
        <Input type="date" value={from} onChange={(e) => setFrom(e.target.value)} required />
      </label>
      <label className="scr-day">
        <span className="micro">To</span>
        <Input type="date" value={to} onChange={(e) => setTo(e.target.value)} required />
      </label>
      <Button type="submit" disabled={Boolean(problem) || !changed}>
        Show these days
      </Button>
      {problem && changed ? (
        <p className="scr-range-problem" role="alert">
          {problem}
        </p>
      ) : null}
    </form>
  );
}

// ───────────────────────────── the answers ─────────────────────────────

function Body({
  data,
  queryKey,
  from,
  to,
}: {
  data: IngredientScreenData;
  queryKey: readonly unknown[];
  from: string;
  to: string;
}) {
  const { hers, others } = countryAnswers(data.regulators);
  const all = [...hers, ...others];
  return (
    <>
      {!data.ingredient.active ? (
        <Notice tone="info">
          This ingredient is paused: the app does not look for it, so notices published while it is paused are not
          matched until it is watched again.
        </Notice>
      ) : null}

      {all.length ? <p className="scr-summary">{summaryLine(all)}</p> : null}

      {hers.length ? (
        <section className="scr-section" aria-label="Her countries">
          <SectionHead index="01" title="Her countries" aside={`${hers.length}`} />
          <div className="scr-countries">
            {hers.map((c) => (
              <CountryBlock key={c.country} c={c} findings={data.findings} queryKey={queryKey} />
            ))}
          </div>
        </section>
      ) : null}

      {others.length ? (
        <section className="scr-section" aria-label="Other authorities">
          <SectionHead index="02" title="Other authorities" aside={`${others.length}`} />
          <div className="scr-countries">
            {others.map((c) => (
              <CountryBlock key={c.country} c={c} findings={data.findings} queryKey={queryKey} />
            ))}
          </div>
        </section>
      ) : null}

      {!all.length ? (
        <Empty title="No authority is read for this screen yet.">
          <p>Add a source on the Sources screen, or her pages, and the answers appear here.</p>
        </Empty>
      ) : null}

      <LabelChanges ingredientId={data.ingredient.id} from={from} to={to} />

      <Literature ing={data.ingredient} lit={data.literature} from={from} to={to} findings={data.findings} queryKey={queryKey} />

      <CodedReactions ingredientId={data.ingredient.id} from={from} to={to} />

      <FaersReports ingredientId={data.ingredient.id} />

      <ClinicalTrials ingredientId={data.ingredient.id} />
    </>
  );
}

function CountryBlock({ c, findings, queryKey }: { c: CountryAnswer; findings: Findings; queryKey: readonly unknown[] }) {
  const sources = new Map(c.sources.map((s) => [s.id, s]));
  const read = c.sources.filter((s) => listsItems(s.kind));
  const labels = sourceLabels(read, c.pages);
  const check = toCheckByHand(c.answer);
  return (
    <article className={cx('scr-country', `is-${c.answer}`)}>
      <header className="scr-country-head">
        <h3 className="scr-country-name">
          <Country name={c.country} code={c.code} />
        </h3>
        <p className="scr-answer">{answerText(c)}</p>
      </header>
      <p className="scr-reads">
        {c.regulators.map((r) => r.name).join(' · ')} — {readsText(c)}
      </p>

      {c.mentions.length ? (
        <ol className="scr-mentions">
          {c.mentions.map((m) => (
            <MentionItem key={m.document_id} m={m} showWhere={c.regulators.length > 1} findings={findings} queryKey={queryKey} />
          ))}
        </ol>
      ) : null}

      {c.pages.length || read.length ? (
        <details className="scr-more" open={check}>
          <summary>{c.pages.length ? `Her pages (${c.pages.length}) and what the app reads` : 'What the app reads'}</summary>
          {c.pages.length ? (
            <ul className="scr-pages">
              {c.pages.map((p) => {
                const st = pageStatus(p, sources);
                const href = safeHref(p.url);
                return (
                  <li key={p.id} className={cx('scr-page', `is-${st.state}`)}>
                    {href ? (
                      <a href={href} target="_blank" rel="noopener noreferrer">
                        {p.label}
                      </a>
                    ) : (
                      <span>{p.label}</span>
                    )}
                    <span className="scr-page-kind">{PAGE_KIND[p.kind]}</span>
                    <span className="scr-page-read">{st.label}</span>
                    {st.note ? <span className="scr-note">{st.note}</span> : null}
                  </li>
                );
              })}
            </ul>
          ) : null}
          {read.length ? (
            <ul className="scr-sources">
              {read.map((s) => {
                const why = offReason(s);
                return (
                  <li key={s.id} className={cx('scr-source', !s.enabled && 'is-off')}>
                    <span>{labels.get(s.id)}</span>
                    {!s.enabled ? <span className="scr-page-read">Switched off</span> : null}
                    {why ? <span className="scr-note">{why}</span> : null}
                  </li>
                );
              })}
            </ul>
          ) : null}
        </details>
      ) : null}
    </article>
  );
}

/** One mention; its notice's clock comes from the screen's data (`findings`), never from a second cache read. */
function MentionItem({
  m,
  showWhere,
  findings,
  queryKey,
}: {
  m: Mention;
  showWhere: boolean;
  findings: Findings;
  queryKey: readonly unknown[];
}) {
  const watch = useContext(WatchLane);
  const href = safeHref(m.link);
  const sections = Array.isArray(m.sections) ? m.sections.filter((s) => typeof s === 'string') : [];
  const byClass = relationTag(m);
  return (
    <li className={cx('scr-mention', m.is_backfill && 'is-history')}>
      <div className="scr-meta">
        <span className="scr-date" title={`First seen ${formatDateTime(m.first_seen_at)}`}>
          {m.published_date ? formatDate(m.published_date) : `Found ${formatDate(m.date)}`}
        </span>
        {m.doc_type !== 'other' ? <span>{DOC_TYPE_LABEL[m.doc_type]}</span> : null}
        {showWhere ? <span>{m.regulator_name}</span> : null}
        {byClass ? (
          <Tag tone="quiet" title={byClass.title}>
            {byClass.text}
          </Tag>
        ) : null}
        {m.is_backfill ? (
          <Tag tone="quiet" title="Found by a look into the past; it was never alerted">
            History
          </Tag>
        ) : null}
      </div>
      <p className="scr-title" lang={m.lang ?? undefined}>
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {m.title}
          </a>
        ) : (
          m.title
        )}
      </p>
      {m.terms.length ? (
        <p className="scr-words">
          <span className="micro">Matched</span>
          {distinctWords(m.terms).map((w) => (
            <span key={w.text} className="scr-word" title={w.langs.map(languageName).join(', ') || undefined}>
              <span lang={w.langs.length === 1 ? w.langs[0] : undefined}>{w.text}</span>
              {w.langs.length === 1 ? <span className="scr-word-lang">{languageName(w.langs[0])}</span> : null}
            </span>
          ))}
        </p>
      ) : null}
      {sections.length ? <p className="scr-sections">Sections changed: {sections.join(', ')}</p> : null}
      {!href && (m.email_id || m.email_r2_key) ? (
        <ReadEmail emailId={m.email_id} r2Key={m.email_r2_key} title={m.title} lang={m.lang} />
      ) : null}
      {watch ? null : (
        <DecisionButtons mention={m} queryKey={queryKey} finding={m.issue_id ? (findings[m.issue_id] ?? null) : null} />
      )}
    </li>
  );
}

// ───────────────────────────── the papers ─────────────────────────────

function Literature({
  ing,
  lit,
  from,
  to,
  findings,
  queryKey,
}: {
  ing: ScreenIngredient;
  lit: ScreenLiterature;
  from: string;
  to: string;
  /** The clocks of the notices of the screen's mentions (finding_state); the papers' own come with their pages. */
  findings: Findings;
  queryKey: readonly unknown[];
}) {
  const qc = useQueryClient();
  const [more, setMore] = useState(false);
  const [ask, setAsk] = useState(false);
  const extra = useMorePapers(ing.id, from, to, more);
  const live = useLiteratureSearch(ask ? ing.id : null, from, to);
  const loaded: Paper[] = [...lit.first, ...(extra.data?.pages.flat() ?? [])];
  // what each paper's notice says, and whether it looks like a case report (0044); case reports first
  // ... and the five-day clock and signal of that notice (finding_state), asked with each page
  const { states, findings: paperFindings, error: stateError } = usePaperStates(ing.id, from, to, loaded);
  const papersKey = paperStateKey(ing.id, from, to);
  const allFindings: Findings = { ...findings, ...paperFindings };
  const papers = orderPapers(loaded, states);
  const cases = papers.filter((p) => states[p.document_id]?.case_report).length;
  const mlm = mlmLabel(useMlmMonitored(ing.id).data);
  const left = lit.papers - papers.length;
  const canMore = left > 0 && (!more || Boolean(extra.hasNextPage));
  // a decision on a paper's notice shows at once on every paper filed under it, on every page loaded
  const onDecision = (issueId: string, d: Decision) =>
    qc.setQueriesData<PaperPage>({ queryKey: papersKey }, (old) =>
      old ? { ...old, states: withPaperDecision(old.states, issueId, d) } : old,
    );

  return (
    <section className="scr-section" aria-label="Literature">
      <SectionHead index="04" title="Literature" aside={`${lit.papers}`} />
      <p className="scr-lit-line">
        {lit.papers
          ? `${plural(lit.papers, 'paper', 'papers')} in these days: ${formatNumber(lit.by_name)} name the ingredient, ` +
            `${formatNumber(lit.by_class)} only its class · ${formatNumber(lit.pubmed)} in PubMed, ` +
            `${formatNumber(lit.pmc)} in PubMed Central, ${formatNumber(lit.europepmc)} in Europe PMC` +
            (lit.preprints ? ` · ${plural(lit.preprints, 'preprint', 'preprints')}, not peer reviewed` : '') +
            (cases ? ` · ${plural(cases, 'possible case report', 'possible case reports')}` : '')
          : 'No paper found by the daily literature watch in these days.'}
      </p>
      {mlm ? (
        <p className="scr-mlm">
          <span className="scr-mlm-label">{mlm.label}</span>
          <span className="scr-mlm-explain">{mlm.explain}</span>
        </p>
      ) : null}

      <LiteratureRefsTable ingredientId={ing.id} from={from} to={to} />

      {lit.by_query.length ? (
        <table className="scr-queries">
          <caption className="micro">What the daily watch searches, and what it found</caption>
          <thead>
            <tr>
              <th scope="col">Search</th>
              <th scope="col">PubMed</th>
              <th scope="col">PubMed Central</th>
              <th scope="col">Europe PMC</th>
            </tr>
          </thead>
          <tbody>
            {lit.by_query.map((q) => (
              <tr key={q.query}>
                <th scope="row">
                  {q.query} <span className="scr-quiet">{q.kind === 'name' ? 'name' : 'class word'}</span>
                </th>
                <td>{formatNumber(q.pubmed)}</td>
                <td>{formatNumber(q.pmc)}</td>
                <td>{formatNumber(q.europepmc)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}

      <div className="scr-live">
        {!ask ? (
          <Button size="sm" onClick={() => setAsk(true)}>
            Count on PubMed and PubMed Central now
          </Button>
        ) : live.isPending ? (
          <Loading label="Asking PubMed and PubMed Central" />
        ) : live.isError ? (
          <Notice tone="error">PubMed and PubMed Central could not be asked: {errorMessage(live.error)}</Notice>
        ) : (
          <ul className="scr-live-list">
            {live.data.queries.map((q) => (
              <li key={q.label}>
                <span className="scr-live-query">{q.label}</span>
                <LiveCount label="PubMed" count={q.pubmed.count} url={q.pubmed.url} error={q.pubmed.error} />
                <LiveCount label="PubMed Central" count={q.pmc.count} url={q.pmc.url} error={q.pmc.error} />
              </li>
            ))}
            <li className="scr-quiet">Counted by publication date, as the two websites count them.</li>
          </ul>
        )}
      </div>

      {papers.length ? (
        <ol className="scr-papers">
          {papers.map((p) => (
            <PaperItem
              key={p.document_id}
              p={p}
              state={states[p.document_id]}
              findings={allFindings}
              queryKey={queryKey}
              papersKey={papersKey}
              onDecision={onDecision}
            />
          ))}
        </ol>
      ) : null}
      {stateError ? (
        <Notice tone="error">
          Whether these papers are case reports could not be read: {errorMessage(stateError)}
        </Notice>
      ) : null}
      {canMore ? (
        <Button
          className="scr-show-more"
          busy={extra.isFetching}
          onClick={() => (more ? void extra.fetchNextPage() : setMore(true))}
        >
          Show {Math.min(left, PAPER_PAGE)} more of {formatNumber(left)}
        </Button>
      ) : null}
      {extra.isError ? <Notice tone="error">More papers could not be loaded: {errorMessage(extra.error)}</Notice> : null}
    </section>
  );
}

function LiveCount({ label, count, url, error }: { label: string; count: number | null; url: string; error?: string }) {
  const href = safeHref(url);
  const text = count === null ? `${label}: no answer${error ? ` (${error})` : ''}` : `${label}: ${formatNumber(count)}`;
  return href ? (
    <a className="scr-live-count" href={href} target="_blank" rel="noopener noreferrer">
      {text}
    </a>
  ) : (
    <span className="scr-live-count">{text}</span>
  );
}

function PaperItem({
  p,
  state,
  findings,
  queryKey,
  papersKey,
  onDecision,
}: {
  p: Paper;
  state: PaperState | undefined;
  findings: Findings;
  queryKey: readonly unknown[];
  papersKey: readonly unknown[];
  onDecision: (issueId: string, d: Decision) => void;
}) {
  const watch = useContext(WatchLane);
  const pubmed = safeHref(p.pubmed_url);
  const pmc = safeHref(p.pmc_url);
  const oa = state?.open_access ?? null;
  const free = oa ? safeHref(oa.url) : null;
  const freeTag = oa && free ? openAccessTag(oa) : null;
  const europepmc = safeHref(p.europepmc_url);
  const isCase = Boolean(state?.case_report);
  return (
    <li className={cx('scr-paper', p.is_backfill && 'is-history', isCase && 'is-case')}>
      <div className="scr-meta">
        <span className="scr-date">{formatDate(p.day)}</span>
        {p.journal ? <span>{p.journal}</span> : null}
        {state?.case_report ? (
          <>
            <Tag tone="warning" title="A valid case is reported within 15 days if serious, 90 if not">
              Possible case report
            </Tag>
            <span className="scr-case-why">{caseReportLabel(state.case_report)}</span>
          </>
        ) : null}
        {p.preprint ? (
          <>
            <Tag tone="warning" title="Posted on a preprint server before any peer review">
              Preprint
            </Tag>
            <span className="scr-case-why">not peer reviewed</span>
          </>
        ) : null}
        {p.by_class ? (
          <Tag tone="quiet" title="Found by a word of its drug class, not by the ingredient's name">
            By class
          </Tag>
        ) : null}
        {p.is_backfill ? (
          <Tag tone="quiet" title="Found by the first look back; it was never alerted">
            History
          </Tag>
        ) : null}
      </div>
      <p className="scr-title" lang={p.lang ?? undefined}>
        {p.title}
      </p>
      {state?.case_report ? <p className="scr-due">{dueLine(state)}</p> : null}
      {state?.case_report ? <OpenCase documentId={p.document_id} /> : null}
      {pubmed || pmc || europepmc || free ? (
        <p className="scr-paper-links">
          {pubmed ? (
            <a href={pubmed} target="_blank" rel="noopener noreferrer">
              PubMed
            </a>
          ) : null}
          {pmc ? (
            <a href={pmc} target="_blank" rel="noopener noreferrer">
              PubMed Central
            </a>
          ) : null}
          {europepmc ? (
            <a href={europepmc} target="_blank" rel="noopener noreferrer">
              Europe PMC
            </a>
          ) : null}
          {free && freeTag ? (
            <span className="scr-free-text">
              <a href={free} target="_blank" rel="noopener noreferrer">
                Free full text
              </a>
              <Tag tone="quiet" title={freeTag.explain}>
                {freeTag.label}
              </Tag>
            </span>
          ) : null}
        </p>
      ) : null}
      {state && !watch ? (
        <DecisionButtons
          mention={state}
          queryKey={queryKey}
          finding={state.issue_id ? (findings[state.issue_id] ?? null) : null}
          papersKey={papersKey}
          onDecision={onDecision}
        />
      ) : null}
    </li>
  );
}
