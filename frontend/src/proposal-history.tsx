import { Mail, Megaphone } from 'lucide-react';
import { can, dateTime, useUser } from './api';
import { outcomes, type ActionProps, type Decision, type Proposal } from './proposal-model';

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
          {proposal.demo_delivery && 'Демо · '}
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
          {coordinator && (
            <>
              {decision.counted_reviews ? (
                <details className="proposal-details">
                  <summary>
                    Учтено при решении · {decision.counted_reviews.length} из {proposal.round.min_reviews}{' '}
                    рецензий
                  </summary>
                  {decision.counted_reviews.map((review) => (
                    <article className="proposal-entry" key={review.reviewer_id}>
                      <strong>{proposal.names[review.reviewer_id] || 'Рецензент'}</strong>
                      <span className="proposal-caption">
                        Версия {review.version} · {dateTime(review.created_at)}
                      </span>
                      <div className="proposal-tags">
                        {Object.entries(review.scores).map(([name, score]) => (
                          <span className="proposal-tag" key={name}>
                            {name} <strong>{score} / 5</strong>
                          </span>
                        ))}
                      </div>
                      <p className="proposal-copy">{review.justification}</p>
                    </article>
                  ))}
                </details>
              ) : (
                <p className="proposal-caption">Состав рецензий на момент этого решения не зафиксирован.</p>
              )}
              <Notification {...props} decision={decision} />
            </>
          )}
        </div>
      ))}
    </section>
  );
}

export function Delivery({ proposal }: { proposal: Proposal }) {
  const { participation, status, confirmation_deadline, organizer_notifications } = proposal;
  if (
    !participation ||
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
      {proposal.demo_delivery && <p className="proposal-caption">Деморежим программы и CRM</p>}
      <p>{states[participation.state] || 'Обрабатываем ответ спикера.'}</p>
      {organizer_notifications?.map((notification) => (
        <p className="proposal-caption" key={notification.proposal_id + notification.created_at}>
          Организаторы уведомлены об освобождении места · {dateTime(notification.created_at)}
        </p>
      ))}
      <span className="proposal-caption">Обновлено {dateTime(participation.updated_at)}</span>
    </section>
  );
}
