import { useEffect, useState } from 'react';
import { AlertTriangle, Check, ClipboardCheck, Send, UserPlus, Users } from 'lucide-react';
import { api, can, dateTime, useUser } from './api';
import { useUnsavedChanges } from './navigation';
import { ConfirmAction, type ActionProps, type Proposal, type Review } from './proposal-model';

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

export function ReviewerActions({ proposal, busy, run }: ActionProps) {
  const user = useUser();
  const { round, version, id } = proposal;
  const previous = proposal.reviews?.find(
    (review) => review.reviewer_id === user.id && review.version === version,
  );
  const [scores, setScores] = useState<Record<string, number>>(() =>
    Object.fromEntries(
      Object.entries(previous?.scores ?? {}).filter(
        ([key, score]) => round.criteria.includes(key) && [1, 2, 3, 4, 5].includes(score),
      ),
    ),
  );
  const [text, setText] = useState(previous?.justification ?? '');
  const [recusing, setRecusing] = useState(false);
  const [reason, setReason] = useState('');
  const paused = proposal.status === 'revision_pending';
  const edited = text.trim() !== (previous?.justification ?? '') ||
    round.criteria.some((key) => scores[key] !== undefined && previous?.scores[key] !== scores[key]);
  useUnsavedChanges(edited || !!reason);
  const changed =
    previous?.counted === false || edited;
  const complete = round.criteria.every((key) => [1, 2, 3, 4, 5].includes(scores[key])) && !!text.trim();

  return (
    <section className="panel proposal-section">
      <h2>
        <ClipboardCheck size={20} />
        Моя рецензия
      </h2>
      {paused ? (
        <p>Оценка приостановлена до согласования правок. При конфликте интересов можно заявить самоотвод.</p>
      ) : previous?.counted === false ? (
        <div className="proposal-warning" role="status">
          <strong>Рецензия не засчитана</strong>
          <p>Проверьте оценки по каждому критерию и обоснование. Затем нажмите «Обновить рецензию».</p>
        </div>
      ) : previous && (
        <div className="proposal-line proposal-success">
          <Check size={17} />
          Рецензия отправлена. До решения комитета её можно изменить.
        </div>
      )}
      {!paused && !recusing && (
        <form
          className="proposal-section"
          onSubmit={(event) => {
            event.preventDefault();
            if (complete && changed)
              void run({
                path: `/api/proposals/${id}/reviews`,
                body: { scores, justification: text.trim(), version },
                success: previous ? 'Рецензия обновлена.' : 'Рецензия отправлена.',
              });
          }}
        >
          <p className="proposal-caption">
            Оцените версию {version} по всем критериям. 1 — низшая оценка, 5 — высшая.
          </p>
          {round.criteria.map((criterion, index) => (
            <fieldset disabled={busy} className="proposal-fields" key={criterion}>
              <legend>{criterion}</legend>
              <div className="proposal-score">
                {[1, 2, 3, 4, 5].map((value) => (
                  <label key={value}>
                    <input
                      type="radio"
                      name={`criterion-${index}`}
                      value={value}
                      checked={scores[criterion] === value}
                      onChange={() => setScores((prev) => ({ ...prev, [criterion]: value }))}
                    />
                    <span>{value}</span>
                  </label>
                ))}
              </div>
            </fieldset>
          ))}
          <label>
            Обоснование
            <textarea
              rows={4}
              maxLength={12000}
              disabled={busy}
              value={text}
              placeholder="Что удалось автору? Какие вопросы остались?"
              onChange={(event) => setText(event.target.value)}
            />
          </label>
          <button type="submit" className="btn primary" disabled={busy || !complete || !changed}>
            <Send size={17} />
            {previous ? 'Обновить рецензию' : 'Отправить рецензию'}
          </button>
        </form>
      )}
      {recusing ? (
        <form
          className="proposal-section"
          onSubmit={(event) => {
            event.preventDefault();
            if (reason.trim())
              void run({
                path: `/api/proposals/${id}/conflict`,
                body: { reason: reason.trim() },
                success: 'Самоотвод зарегистрирован. Назначение снято.',
                leave: true,
              });
          }}
        >
          <div className="proposal-warning">
            <h3>
              <AlertTriangle size={18} />
              Конфликт интересов
            </h3>
            <p>Назначение будет снято. Комитет увидит причину и исключит вашу оценку из подсчёта.</p>
          </div>
          <label>
            Причина самоотвода
            <textarea
              rows={3}
              maxLength={12000}
              disabled={busy}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              placeholder="Например, я работаю с автором"
            />
          </label>
          <button className="btn danger" disabled={busy || !reason.trim()} type="submit">
            Подтвердить самоотвод
          </button>
          <button className="btn" type="button" disabled={busy} onClick={() => setRecusing(false)}>
            Отмена
          </button>
        </form>
      ) : (
        <button type="button" className="btn" disabled={busy} onClick={() => setRecusing(true)}>
          <AlertTriangle size={16} />
          Заявить самоотвод
        </button>
      )}
    </section>
  );
}

function ReviewItem({ proposal, review }: { proposal: Proposal; review: Review }) {
  const used = proposal.decisions?.some((decision) =>
    decision.counted_reviews?.some((saved) =>
      saved.version === review.version && saved.reviewer_id === review.reviewer_id && saved.created_at === review.created_at,
    ),
  );
  return (
    <article className="proposal-entry">
      <div className="proposal-between">
        <strong>{proposal.names[review.reviewer_id] || 'Рецензент'}</strong>
        <span className="proposal-caption">
          Версия {review.version} · {dateTime(review.created_at)}
        </span>
      </div>
      {used ? <span className="proposal-line proposal-success"><Check size={16}/>Учтена при принятии решения</span> : review.counted === false && (
        <span className="proposal-caption">Не входит в текущий подсчёт</span>
      )}
      <div className="proposal-tags">
        {Object.entries(review.scores).map(([key, value]) => (
          <span key={key} className="proposal-tag">
            {key} <strong>{String(value)} / 5</strong>
          </span>
        ))}
      </div>
      <p className="proposal-copy">{review.justification}</p>
    </article>
  );
}

export function Reviews({ proposal }: { proposal: Proposal }) {
  const user = useUser();
  const reviews = (proposal.reviews ?? []).filter(
    (review) => proposal.role === 'coordinator' || review.reviewer_id === user.id,
  );
  if (!reviews.length) return null;
  const current = reviews.filter((review) => review.version === proposal.version);
  const previous = reviews.filter((review) => review.version !== proposal.version);
  const render = (review: Review) => (
    <ReviewItem key={`${review.version}-${review.reviewer_id}`} proposal={proposal} review={review} />
  );
  return (
    <section className="panel proposal-section">
      <h2>
        <ClipboardCheck size={20} />
        Рецензии
      </h2>
      {current.map(render)}
      {previous.length > 0 && (
        <details className="proposal-details">
          <summary>Прошлые версии · {previous.length}</summary>
          {previous.map(render)}
        </details>
      )}
    </section>
  );
}
