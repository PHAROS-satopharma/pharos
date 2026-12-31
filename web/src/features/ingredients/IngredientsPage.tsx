import { Fragment, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { supabase } from '../../lib/supabase';
import { errorMessage, unwrap, unwrapChanged } from '../../lib/api';
import { personNames } from '../../lib/people';
import { useAuth } from '../../lib/auth';
import { useCountryIndex } from '../../lib/regulators';
import { formatCairoDate } from '../../lib/format';
import { MODE_LABEL, TERM_KIND_LABEL, languageName } from '../../lib/labels';
import type { Ingredient, IngredientTerm } from '../../lib/types';
import { Button } from '../../ui/Button';
import { Toggle } from '../../ui/Input';
import { Empty, ErrorNote, Loading, Notice } from '../../ui/States';
import { Table } from '../../ui/Table';
import { Tag } from '../../ui/Tag';
import { cx } from '../../ui/cx';
import { PageHead } from '../../ui/Text';
import { Stat, StatRow } from '../../ui/Stat';
import { AddIngredient } from './AddIngredient';
import { EditIngredient } from './EditIngredient';
import { JapanCodeEdit } from './JapanCodeEdit';
import { localTerms } from './japanCode';
import { RemoveIngredient } from './RemoveIngredientPanel';
import { Readiness } from './ReadinessPanel';
import { MatchAudit } from './MatchAuditPanel';
import { SearchProfile } from './SearchProfilePanel';
import { DRUG_CLASS_SELECT, classesOf, type DrugClass } from './drugClasses';

interface IngredientWithTerms extends Ingredient {
  confirmed_by_person: { full_name: string } | null;
  ingredient_term: IngredientTerm[];
}

function TermsList({ terms }: { terms: IngredientTerm[] }) {
  const byLang = new Map<string, IngredientTerm[]>();
  for (const t of terms) byLang.set(t.lang, [...(byLang.get(t.lang) ?? []), t]);
  const idx = useCountryIndex();
  const langs = [...byLang.keys()].sort((a, b) => languageName(a).localeCompare(languageName(b)));
  if (langs.length === 0) return <p className="muted small">No terms yet.</p>;
  return (
    <div className="terms-read">
      {langs.map((l) => (
        <div key={l} className="terms-read-group">
          <span className="terms-read-head">
            <span className="micro">{languageName(l)}</span>
            <span className="micro muted">{(byLang.get(l) ?? []).length}</span>
          </span>
          <ul>
            {(byLang.get(l) ?? []).map((t) => (
              <li key={t.id}>
                <span dir="auto" lang={l} className="term-word">
                  {t.term}
                </span>{' '}
                <span className="muted small">
                  {TERM_KIND_LABEL[t.kind]} · {MODE_LABEL[t.mode]}
                  {t.country_code ? ` · ${idx.nameOf(t.country_code)} only` : ''}
                  {t.exclusions.length ? ` · never: ${t.exclusions.join(', ')}` : ''}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

export function IngredientsPage() {
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const idx = useCountryIndex();
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [edited, setEdited] = useState<string | null>(null);
  // A deleted ingredient's row leaves the list: its "Deleted …" answer is shown here instead.
  const [removedNote, setRemovedNote] = useState<string | null>(null);

  const list = useQuery({
    queryKey: ['ingredients'],
    queryFn: async () => {
      const rows =
        unwrap<Omit<IngredientWithTerms, 'confirmed_by_person'>[] | null>(
          await supabase
            .from('ingredient')
            .select(
              'id,inn_en,atc_code,wikidata_qid,rxcui,active,lane,confirmed_by,confirmed_at,created_at,' +
                'ingredient_term(id,ingredient_id,lang,country_code,term,kind,mode,exclusions,source,verified_by,verified_at)',
            )
            .order('inn_en'),
        ) ?? [];
      // Who confirmed it: from person_directory, because the person table shows a non-admin only their own row.
      const names = await personNames(rows.map((r) => r.confirmed_by));
      return rows.map((r): IngredientWithTerms => {
        const name = r.confirmed_by ? names.get(r.confirmed_by) : undefined;
        return { ...r, confirmed_by_person: name ? { full_name: name } : null };
      });
    },
  });

  // The drug classes and their words (classes from the ATC code are made by the daily job).
  const classes = useQuery({
    queryKey: ['drug-classes'],
    queryFn: async () => {
      const rows =
        unwrap<DrugClass[] | null>(await supabase.from('drug_class').select(DRUG_CLASS_SELECT).order('name_en')) ?? [];
      const names = await personNames(rows.map((r) => r.confirmed_by));
      return rows.map((r) => ({ ...r, confirmed_by_name: r.confirmed_by ? (names.get(r.confirmed_by) ?? null) : null }));
    },
  });

  const setActive = useMutation({
    mutationFn: async ({ id, active }: { id: string; active: boolean }) => {
      unwrapChanged(await supabase.from('ingredient').update({ active }).eq('id', id).select('id'), 'this ingredient');
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['ingredients'] }),
  });

  // Confirming saves the ingredient as it stands, with no new terms: the database records who confirmed
  // it and when (save_ingredient sets both from the signed-in admin; terms and classes are only added).
  const confirm = useMutation({
    mutationFn: async (i: IngredientWithTerms) => {
      const id = unwrap<string>(
        await supabase.rpc('save_ingredient', {
          p: { inn_en: i.inn_en, atc_code: i.atc_code, wikidata_qid: i.wikidata_qid, rxcui: i.rxcui, terms: [] },
        }),
      );
      if (id !== i.id) throw new Error(`the database matched a different ingredient to ${i.inn_en}`);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['ingredients'] }),
  });

  const figures = useMemo(() => {
    const all = list.data ?? [];
    const terms = all.flatMap((i) => i.ingredient_term);
    return {
      watched: all.filter((i) => i.active).length,
      paused: all.filter((i) => !i.active).length,
      names: terms.length,
      languages: new Set(terms.map((t) => t.lang)).size,
    };
  }, [list.data]);

  const existingAtc = useMemo(
    () => new Set((list.data ?? []).map((i) => i.atc_code).filter((x): x is string => Boolean(x))),
    [list.data],
  );
  // An ingredient with no ATC code (a herbal such as Ivy leaf) is known by its name.
  const existingNames = useMemo(
    () => new Set((list.data ?? []).map((i) => i.inn_en.trim().toLowerCase())),
    [list.data],
  );

  return (
    <div className="page">
      <PageHead
        eyebrow="Watchlist"
        title="Ingredients"
        lede="Each ingredient is looked for under every name it carries, in each regulator’s own language."
        actions={
          isAdmin && !adding ? (
            <Button
              variant="primary"
              onClick={() => {
                setAdding(true);
                setSaved(false);
              }}
            >
              Add ingredient
            </Button>
          ) : null
        }
      />

      {adding ? (
        <AddIngredient
          existingAtc={existingAtc}
          existingNames={existingNames}
          onDone={() => {
            setAdding(false);
            setSaved(true);
          }}
        />
      ) : null}
      {saved && !adding ? <Notice tone="ok">The watchlist is up to date.</Notice> : null}
      {removedNote ? <Notice tone="ok">{removedNote}</Notice> : null}
      {setActive.isError ? <Notice tone="error">Not changed: {errorMessage(setActive.error)}</Notice> : null}
      {confirm.isError ? <Notice tone="error">Not confirmed: {errorMessage(confirm.error)}</Notice> : null}

      {list.isPending ? (
        <Loading label="Reading the watchlist" />
      ) : list.isError ? (
        <ErrorNote title="The watchlist could not be loaded." error={list.error} onRetry={() => void list.refetch()} />
      ) : list.data.length === 0 ? (
        <Empty title="The watchlist is empty.">
          <p>
            {isAdmin
              ? 'Add the first ingredient. PHAROS gathers its names in every language for you to check.'
              : 'An administrator adds the ingredients to watch.'}
          </p>
        </Empty>
      ) : (
        <>
          <StatRow label="The watchlist in figures">
            <Stat value={figures.watched} label="Watched" tone="ok" />
            {figures.paused > 0 ? <Stat value={figures.paused} label="Paused" tone="quiet" /> : null}
            <Stat value={figures.names} label="Names looked for" />
            <Stat value={figures.languages} label="Languages" />
          </StatRow>
          <Table className="ingredients">
            <thead>
              <tr>
                <th scope="col">Ingredient</th>
                <th scope="col">Names looked for</th>
                <th scope="col">Local codes</th>
                <th scope="col">Confirmed</th>
                <th scope="col">Watched</th>
              </tr>
            </thead>
            <tbody>
              {list.data.map((i) => {
                const langs = [...new Set(i.ingredient_term.map((t) => t.lang))].map(languageName).sort();
                const local = localTerms(i.ingredient_term, idx.nameOf);
                const isOpen = open === i.id;
                const ofClass = classesOf(i.id, classes.data ?? []);
                return (
                  <Fragment key={i.id}>
                    <tr className={cx('ingredient-row', !i.active && 'is-off', isOpen && 'is-open')}>
                      <td className="col-ingredient">
                        <button
                          type="button"
                          className="ingredient-toggle"
                          aria-expanded={isOpen}
                          aria-label={isOpen ? `Hide the names of ${i.inn_en}` : `Show every name of ${i.inn_en}`}
                          title={isOpen ? 'Hide the names' : 'Show every name'}
                          onClick={() => setOpen(isOpen ? null : i.id)}
                        >
                          <span className="disclosure" aria-hidden="true" />
                        </button>
                        <Link
                          to={`/ingredients/${i.id}`}
                          className="ingredient-name ingredient-link"
                          title="Every source, for the days you choose"
                        >
                          {i.inn_en}
                        </Link>
                        <span className="cell-sub">
                          {i.atc_code ? (
                            <>
                              ATC <span className="mono">{i.atc_code}</span>
                            </>
                          ) : (
                            'No ATC code'
                          )}
                          {ofClass.length ? ` · ${ofClass.map((c) => c.name_en).join(', ')}` : ''}
                        </span>
                        {i.lane === 'watch' ? (
                          <span className="cell-sub">
                            Product watch: not pharmacovigilance. It is in no report and takes no decision; its
                            notices and studies go on Telegram only to the people subscribed to it by name.
                          </span>
                        ) : null}
                        <Readiness ingredientId={i.id} active={i.active} />
                        <MatchAudit ingredientId={i.id} active={i.active} />
                      </td>
                      <td className="col-names">
                        <span className="names-count">
                          <span className="names-figure">{i.ingredient_term.length}</span>{' '}
                          {i.ingredient_term.length === 1 ? 'name' : 'names'}
                          {langs.length ? ` in ${langs.length} ${langs.length === 1 ? 'language' : 'languages'}` : ''}
                        </span>
                        {langs.length ? <span className="cell-sub">{langs.join(', ')}</span> : null}
                      </td>
                      <td className="col-countries">
                        {local.length ? (
                          local.map((l) => (
                            <span key={`${l.where}:${l.term}`} className="local-term">
                              <span className={cx('cell-line', l.isCode && 'mono')}>{l.term}</span>
                              <span className="cell-sub">
                                {l.isCode ? `${l.where}'s drug code, for its label watch` : `Looked for in ${l.where} only`}
                              </span>
                            </span>
                          ))
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td className="col-confirmed">
                        {i.confirmed_at ? (
                          <>
                            <span className="cell-line">{i.confirmed_by_person?.full_name ?? 'Someone'}</span>
                            <span className="cell-sub mono">{formatCairoDate(i.confirmed_at)}</span>
                          </>
                        ) : isAdmin && i.active ? (
                          <Button
                            size="sm"
                            disabled={confirm.isPending}
                            onClick={() => confirm.mutate(i)}
                            aria-label={`Confirm ${i.inn_en}`}
                            title="Records that you have checked this ingredient and its search terms."
                          >
                            Confirm
                          </Button>
                        ) : (
                          <Tag tone="quiet">Not confirmed</Tag>
                        )}
                      </td>
                      <td className="col-watched">
                        {isAdmin ? (
                          <Toggle
                            checked={i.active}
                            disabled={setActive.isPending}
                            onChange={(v) => setActive.mutate({ id: i.id, active: v })}
                            label={i.active ? 'Yes' : 'Paused'}
                          />
                        ) : (
                          <span>{i.active ? 'Yes' : 'Paused'}</span>
                        )}
                      </td>
                    </tr>
                    {isOpen ? (
                      <tr className="row-detail">
                        <td colSpan={5}>
                          <SearchProfile
                            ingredient={i}
                            terms={i.ingredient_term}
                            classes={classes.data ?? []}
                            classesFailed={classes.isError}
                            isAdmin={isAdmin}
                            languages={idx.languages}
                          />
                          {isAdmin ? <JapanCodeEdit ingredientId={i.id} terms={i.ingredient_term} /> : null}
                          {isAdmin && editing === i.id ? (
                            <EditIngredient
                              key={i.id}
                              ingredient={i}
                              onDone={(didSave) => {
                                setEditing(null);
                                setEdited(didSave ? i.id : null);
                              }}
                            />
                          ) : (
                            <>
                              <h3 className="dc-section-head names-head">
                                <span className="micro">Names looked for</span>
                                {isAdmin ? (
                                  <Button
                                    size="sm"
                                    onClick={() => {
                                      setEditing(i.id);
                                      setEdited(null);
                                    }}
                                  >
                                    Edit names
                                  </Button>
                                ) : null}
                              </h3>
                              {edited === i.id ? <Notice tone="ok">Saved. The names below are the ones looked for.</Notice> : null}
                              <TermsList terms={i.ingredient_term} />
                            </>
                          )}
                          {isAdmin && editing !== i.id ? (
                            <RemoveIngredient
                              key={`rm-${i.id}`}
                              id={i.id}
                              name={i.inn_en}
                              onDeleted={setRemovedNote}
                            />
                          ) : null}
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                );
              })}
            </tbody>
          </Table>
        </>
      )}
    </div>
  );
}
