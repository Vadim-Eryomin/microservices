import { useState } from 'react';
import { Check, ClipboardList, Mail, Megaphone, Send } from 'lucide-react';
import { can, dateTime, useUser } from './api';
import { ConfirmAction, isOpen, type ActionProps, type Decision, type Proposal } from './proposal-model';

const outcomes = {
  accepted: 'Доклад принят',
  rejected: 'Доклад отклонён',
  revision_requested: 'Нужна доработка',
};

export function DecisionActions({ proposal, busy, run }: ActionProps) {
  const user = useUser();
  const { id, status, round, completed_reviews = 0 } = proposal;
  const [outcome, setOutcome] = useState('');
  const [feedback, setFeedback] = useState('');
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
          {proposal.delivery_mode === 'production'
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

function Notification({ proposal, run, busy, decision }: ActionProps & { decision: Decision }) {
  const user = useUser();
  const item = proposal.notifications?.find((n) => n.decision_id === decision.id);
  if (!item) return null;
  const label =
    item.status === 'sent'
      ? 'Письмо отправлено'
      : item.status === 'failed'
        ? 'Письмо не отправлено'
        : 'Письмо в очереди';
  return (
    <div className="proposal-between">
      <div className="proposal-caption">
        <p className="proposal-line">
          <Mail size={16} />
          {proposal.delivery_mode !== 'production' && 'Демо · '}
          {label}
          {item.sent_at && ` · ${dateTime(item.sent_at)}`}
        </p>
        {item.attempts > 0 && <p>Попыток отправки — {item.attempts}</p>}
        {item.status !== 'sent' && item.next_attempt_at && (
          <p>Следующая попытка — {dateTime(item.next_attempt_at)}</p>
        )}
      </div>
      {item.status === 'failed' && can(user, 'notification.retry', proposal.round.edition_id) && (
        <button
          className="btn small"
          disabled={busy}
          onClick={() =>
            run({
              path: `/api/notifications/${decision.id}/retry`,
              success: 'Письмо снова в очереди на отправку.',
            })
          }
        >
          Повторить отправку
        </button>
      )}
    </div>
  );
}

export function Decisions(props: ActionProps) {
  const { proposal } = props;
  const coordinator = proposal.role === 'coordinator';
  const decisions = (proposal.decisions ?? []).filter((decision) => decision.published_at).reverse();
  if (!decisions.length) return null;
  return (
    <section className="panel proposal-section">
      <h2>
        <Megaphone size={20} />
        {decisions.length > 1 ? 'Решения комитета' : 'Решение комитета'}
      </h2>
      {decisions.map((decision) => (
        <div key={decision.id} className="proposal-entry">
          <div className="proposal-between">
            <strong>{outcomes[decision.outcome]}</strong>
            <span className="proposal-caption">
              Версия {decision.version} · {dateTime(decision.published_at!)}
            </span>
          </div>
          {decision.speaker_feedback && <p className="proposal-copy">{decision.speaker_feedback}</p>}
          {coordinator && <Notification {...props} decision={decision} />}
        </div>
      ))}
    </section>
  );
}

export function Delivery({ proposal }: { proposal: Proposal }) {
  const { saga, status, confirmation_deadline, organizer_notifications } = proposal;
  if (
    !saga ||
    !['accepted', 'confirmed', 'not_confirmed', 'declined', 'declined_after_confirmation'].includes(status)
  )
    return null;
  const states: Record<string, string> = {
    awaiting_confirmation: confirmation_deadline
      ? `Ожидаем ответ до ${dateTime(confirmation_deadline)}.`
      : 'Ожидаем ответ спикера.',
    notifying: 'Передаём подтверждение организаторам и в программу конференции.',
    completed: 'Подтверждение передано организаторам и в программу конференции.',
    releasing_slot: 'Спикер отказался от участия. Освобождаем место в программе.',
    notifying_release: 'Место освобождено. Уведомляем организаторов.',
    compensated: status === 'declined_after_confirmation' ? 'Место в программе освобождено.' : 'Резерв снят.',
  };
  return (
    <section className="panel proposal-section">
      <h2>Участие в программе</h2>
      {proposal.delivery_mode !== 'production' && (
        <p className="proposal-caption">Деморежим программы и CRM</p>
      )}
      <p>{states[saga.state] || 'Обрабатываем ответ спикера.'}</p>
      {organizer_notifications?.map((notification) => (
        <p className="proposal-caption" key={notification.event_id}>
          Организаторы уведомлены об освобождении места · {dateTime(notification.created_at)}
        </p>
      ))}
      <span className="proposal-caption">Обновлено {dateTime(saga.updated_at)}</span>
    </section>
  );
}
