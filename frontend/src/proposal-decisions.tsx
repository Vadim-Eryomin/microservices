import { useState } from 'react';
import { Check, ClipboardList, Megaphone, Send } from 'lucide-react';
import { can, dateTime, useUser } from './api';
import { useUnsavedChanges } from './navigation';
import { outcomes, ConfirmAction, isOpen, type ActionProps } from './proposal-model';

export function DecisionActions({ proposal, busy, run }: ActionProps) {
  const user = useUser();
  const { id, status, round, completed_reviews = 0 } = proposal;
  const [outcome, setOutcome] = useState('');
  const [feedback, setFeedback] = useState('');
  useUnsavedChanges(!!(outcome || feedback));
  const manage = can(user, 'decision.manage', round.edition_id);
  if (!manage && status !== 'decision_pending') return null;

  if (status === 'revision_pending') {
    const path = `/api/proposals/${id}/revision-approval`;
    return (
      <section className="panel proposal-section">
        <h2>Согласовать правки</h2>
        <p className="proposal-caption">
          После одобрения версии {proposal.version} все назначения снимутся. Для повторной оценки назначьте
          рецензентов заново.
        </p>
        <button
          className="btn primary"
          disabled={busy}
          onClick={() =>
            run({
              path,
              body: { approved: true, version: proposal.version },
              success: 'Правки одобрены. Назначьте рецензентов для новой версии.',
            })
          }
        >
          <Check size={17} />
          Одобрить правки
        </button>
        <ConfirmAction
          label="Отклонить правки"
          confirm="Отклонить"
          busy={busy}
          detail={`Продолжить работу с версией ${proposal.approved_version}? Предложение останется в истории.`}
          onConfirm={() =>
            run({ path, body: { approved: false, version: proposal.version }, success: 'Правки отклонены.' })
          }
        />
      </section>
    );
  }

  if (status === 'decision_pending') {
    const pending = proposal.decisions?.find((d) => !d.published_at && d.version === proposal.version);
    return pending ? (
      <section className="panel proposal-section">
        <h2>
          <Megaphone size={20} />
          Публикация решения
        </h2>
        <strong>{outcomes[pending.outcome]}</strong>
        {pending.speaker_feedback && <p className="proposal-copy">{pending.speaker_feedback}</p>}
        <p className="proposal-caption">
          После публикации спикер увидит решение и комментарий в кабинете.{' '}
          {!proposal.demo_delivery
            ? 'Копия уйдёт по почте.'
            : 'В деморежиме письмо сохраняется в тестовом почтовом ящике.'}
        </p>
        {pending.outcome === 'accepted' && (
          <p className="proposal-caption">
            {round.confirmation_days
              ? `Срок подтверждения в днях — ${round.confirmation_days}. Отсчёт начнётся при публикации.`
              : 'Сначала задайте срок подтверждения в настройках раунда.'}
          </p>
        )}
        {manage && (
          <button
            className="btn primary"
            disabled={busy || (pending.outcome === 'accepted' && !round.confirmation_days)}
            onClick={() =>
              run({
                path: `/api/proposals/${id}/decisions/${pending.id}/publish`,
                success: 'Решение опубликовано. Спикер увидит его в кабинете.',
              })
            }
          >
            <Send size={17} />
            Опубликовать решение
          </button>
        )}
      </section>
    ) : null;
  }

  if (!['in_review', 'submitted'].includes(status)) return null;
  const open = isOpen(round);
  const enough = completed_reviews >= round.min_reviews;
  return (
    <section className="panel proposal-section">
      <h2>
        <ClipboardList size={20} />
        Решение комитета
      </h2>
      {!enough && (
        <p className="proposal-caption">
          Для решения нужно собрать минимальное число рецензий на текущую версию.
        </p>
      )}
      {open && (
        <>
          <p className="proposal-caption">
            Решение можно принять после закрытия приёма. Приём открыт до {dateTime(round.deadline)}.
          </p>
          {can(user, 'round.manage', round.edition_id) && (
            <ConfirmAction
              label="Закрыть приём"
              confirm="Закрыть приём"
              busy={busy}
              detail="Закрыть приём заявок во всём выпуске раньше срока? Подать новые заявки после этого будет нельзя."
              onConfirm={() =>
                run({ path: `/api/rounds/${round.id}/close`, success: 'Приём заявок закрыт.' })
              }
            />
          )}
        </>
      )}
      {enough && !open && (
        <form
          className="proposal-section"
          onSubmit={(event) => {
            event.preventDefault();
            if (outcome)
              void run({
                path: `/api/proposals/${id}/decisions`,
                body: { outcome, speaker_feedback: feedback.trim(), version: proposal.version },
                success: 'Решение принято. Проверьте текст перед публикацией.',
              });
          }}
        >
          <label>
            Итог рассмотрения
            <select value={outcome} disabled={busy} onChange={(event) => setOutcome(event.target.value)}>
              <option value="">Выберите решение</option>
              <option value="accepted">Принять</option>
              <option value="revision_requested">Запросить доработку</option>
              <option value="rejected">Отклонить</option>
            </select>
          </label>
          {outcome === 'accepted' && (
            <p className="proposal-caption">
              В этом выпуске можно принять один доклад каждого основного спикера.
            </p>
          )}
          <label>
            Комментарий спикеру
            <textarea
              disabled={busy}
              placeholder={
                outcome === 'revision_requested' ? 'Какие правки нужно внести?' : 'Объясните решение комитета'
              }
              rows={4}
              maxLength={12000}
              value={feedback}
              onChange={(event) => setFeedback(event.target.value)}
            />
          </label>
          <p className="proposal-caption">
            Проверьте выбор. После принятия решения изменить его и рецензии уже нельзя. Спикер увидит
            результат после отдельной публикации.
          </p>
          <button type="submit" className="btn primary" disabled={busy || !outcome}>
            Принять решение
          </button>
        </form>
      )}
    </section>
  );
}
