import { Link } from 'react-router-dom';
import { AlertTriangle } from 'lucide-react';
import { can, useUser } from './api';
import { ConfirmAction, type ActionProps } from './proposal-model';
import { Status } from './ui';

export function AcceptanceConflict({ proposal, busy, run }: ActionProps) {
  const user = useUser();
  const candidates = proposal.acceptance_candidates ?? [];
  const confirmed = candidates.filter((candidate) => candidate.status === 'confirmed');
  const current = confirmed[0]?.id === proposal.id;
  const releasing = candidates.some((candidate) => candidate.status === 'releasing_slot');
  const authorized = can(user, 'decision.manage', proposal.round.edition_id) && candidates.length > 1;
  return (
    <section className="panel proposal-section">
      <h2>
        <AlertTriangle size={19} />
        Выберите один доклад
      </h2>
      <p>
        У спикера есть несколько принятых докладов одного выпуска. Пока комитет проверяет выбор, новые
        подтверждения приостановлены.
      </p>
      {candidates.map((item) => (
        <div className="proposal-entry" key={item.id}>
          {item.id === proposal.id ? (
            <strong>{item.title} · текущая заявка</strong>
          ) : (
            <Link to={`/proposals/${item.id}/show?role=coordinator`}>{item.title}</Link>
          )}
          <div>
            <Status status={item.status} />
          </div>
        </div>
      ))}
      {!authorized ? (
        <p className="proposal-warning">
          Обратитесь к координатору с правом принятия решения и доступом ко всем этим заявкам.
        </p>
      ) : releasing ? (
        <p className="proposal-warning">Дождитесь освобождения места в программе и обновите заявку.</p>
      ) : confirmed.length > 1 ? (
        <p className="proposal-warning">
          Подтверждены несколько выступлений. Сверьте программу со спикером и попросите его отказаться от
          лишних выступлений.
        </p>
      ) : confirmed.length === 1 && !current ? (
        <p className="proposal-warning">
          Оставить можно только подтверждённое выступление. Откройте его по ссылке выше.
        </p>
      ) : (
        <ConfirmAction
          label="Оставить этот доклад"
          confirm="Подтвердить выбор"
          detail={`Оставить «${proposal.current_version.title}»? Остальные принятые заявки этого спикера в выпуске будут сняты. Их история сохранится.`}
          busy={busy}
          onConfirm={() =>
            run({
              path: `/api/proposals/${proposal.id}/resolve-acceptance`,
              success: 'Выбран один доклад спикера. Остальные заявки сохранены в истории.',
            })
          }
        />
      )}
    </section>
  );
}
