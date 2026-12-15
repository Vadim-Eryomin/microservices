import { useEffect, useState } from 'react';
import { UserPlus, Users } from 'lucide-react';
import { api, can, useUser } from './api';
import { ConfirmAction, type ActionProps } from './proposal-model';

type Reviewer = { id: string; display_name: string };

export function Assignments({ proposal, busy, run }: ActionProps) {
  const user = useUser();
  const { id, round, names, versions, status } = proposal;
  const [people, setPeople] = useState<Reviewer[]>();
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const allow =
    ['submitted', 'in_review'].includes(status) && can(user, 'review.assignment.manage', round.edition_id);
  const assigned = (proposal.assignments ?? []).filter((a) => a.status === 'assigned');
  const conflicts = proposal.conflicts ?? [];
  const completed = proposal.completed_reviews ?? 0;
  const path = `/api/proposals/${id}/assignments`;

  useEffect(() => {
    if (!allow) return;
    let active = true;
    setError('');
    setPeople(undefined);
    api<Reviewer[]>(`/auth/reviewers?edition_id=${encodeURIComponent(round.edition_id)}`)
      .then((items) => {
        if (active) setPeople(items);
      })
      .catch((reason) => {
        if (active) setError(reason instanceof Error ? reason.message : 'Не удалось загрузить список.');
      });
    return () => {
      active = false;
    };
  }, [round, allow, attempt]);

  const excluded = new Set([
    proposal.speaker_id,
    ...versions.flatMap((v) => v.authors),
    ...assigned.map((a) => a.reviewer_id),
    ...conflicts.map((c) => c.reviewer_id),
  ]);
  const available = people?.filter((person) => !excluded.has(person.id));

  return (
    <section className="panel proposal-section">
      <h2>
        <Users size={20} />
        Рецензенты
      </h2>
      <div className="proposal-between">
        <span className="muted">Получено рецензий</span>
        <strong>
          {completed} из {round.min_reviews}
        </strong>
      </div>
      <progress
        className="proposal-progress"
        aria-label="Получено рецензий"
        value={Math.min(completed, round.min_reviews)}
        max={round.min_reviews}
      />
      {assigned.map(({ reviewer_id }) => {
        const review = proposal.reviews?.find(
          (item) => item.reviewer_id === reviewer_id && item.version === proposal.version,
        );
        const name = names[reviewer_id] || 'Рецензент';
        return (
          <div key={reviewer_id} className="proposal-between">
            <div>
              <strong>{name}</strong>
              <p className="proposal-caption">{review?.counted ? 'Рецензия получена' : 'Ждём рецензию'}</p>
            </div>
            {allow && (
              <ConfirmAction
                small
                busy={busy}
                label="Снять"
                confirm="Снять назначение"
                detail={`${name} потеряет доступ к заявке. Снять назначение?`}
                onConfirm={() =>
                  run({
                    path: `${path}/${encodeURIComponent(reviewer_id)}`,
                    method: 'DELETE',
                    success: 'Назначение снято.',
                  })
                }
              />
            )}
          </div>
        );
      })}
      {conflicts.map(({ reviewer_id, reason }) => (
        <div className="proposal-warning" key={reviewer_id}>
          <strong>{names[reviewer_id] || 'Рецензент'} · самоотвод</strong>
          <p className="proposal-copy">{reason}</p>
          <p>Оценка исключена из подсчёта.</p>
        </div>
      ))}
      {allow &&
        (error ? (
          <div className="proposal-section">
            <p role="alert" className="error">
              {error}
            </p>
            <button className="btn small" disabled={busy} onClick={() => setAttempt((value) => value + 1)}>
              Повторить поиск
            </button>
          </div>
        ) : !available ? (
          <p className="muted" role="status">
            Ищем рецензентов…
          </p>
        ) : !available.length ? (
          <p className="proposal-caption">
            Свободных рецензентов нет. Можно добавить участников в группу рецензентов этого выпуска.
          </p>
        ) : (
          <form
            className="proposal-section"
            onSubmit={async (event) => {
              event.preventDefault();
              if (
                selected &&
                (await run({ path, body: { reviewer_id: selected }, success: 'Рецензент назначен.' }))
              )
                setSelected('');
            }}
          >
            <label>
              {conflicts.length && completed < round.min_reviews ? 'Выберите замену' : 'Назначить рецензента'}
              <select value={selected} disabled={busy} onChange={(event) => setSelected(event.target.value)}>
                <option value="">Выберите рецензента</option>
                {available.map((person) => (
                  <option key={person.id} value={person.id}>
                    {person.display_name}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="submit"
              className="btn primary"
              disabled={busy || !available.some((person) => person.id === selected)}
            >
              <UserPlus size={17} />
              Назначить
            </button>
          </form>
        ))}
    </section>
  );
}
