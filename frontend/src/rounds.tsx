import { Link, useLocation } from 'react-router-dom';
import { ArrowLeft, ArrowRight, CalendarDays, Plus } from 'lucide-react';
import { useState } from 'react';
import { api, can, dateTime, useAction, useLoad, useUser, type Round } from './api';
import { Failure, Loading, Status } from './ui';
import { RoundForm } from './round-form';

export default function Rounds() {
  const user = useUser();
  const { pathname } = useLocation();
  const create = pathname === '/rounds/create';
  const rid = pathname.split('/')[2];
  const { data, error, retry } = useLoad<Round[]>('/api/rounds');
  if (error) return <Failure error={error} retry={retry} />;
  if (!data) return <Loading />;
  const selected = data.find((r) => r.id === rid);
  if (create && can(user, 'round.manage')) return <RoundForm rounds={data} refresh={retry} />;
  return (
    <div className="stack">
      <div className="section-title">
        <h1>Раунды отбора</h1>
        {can(user, 'round.manage') && (
          <Link className="btn primary" to="/rounds/create">
            <Plus />
            Открыть раунд
          </Link>
        )}
      </div>
      {selected && (
        <Link to="/rounds" className="back">
          <ArrowLeft size={17} />
          Все раунды
        </Link>
      )}
      {!data.length && (
        <div className="panel blank">
          <span className="blank-icon">
            <CalendarDays />
          </span>
          <div>
            <h3>Раундов пока нет</h3>
            <p className="muted">Организатор задаёт сроки и критерии оценки перед началом приёма.</p>
          </div>
        </div>
      )}
      {(selected ? [selected] : data).map((round) => (
        <RoundPanel key={round.id} round={round} refresh={retry} />
      ))}
    </div>
  );
}
function RoundPanel({ round, refresh }: { round: Round; refresh: () => void }) {
  const [confirm, setConfirm] = useState(false);
  const action = useAction();
  const user = useUser();
  const manage = can(user, 'round.manage', round.edition_id);
  return (
    <article className="panel stack">
      <div className="section-title">
        <h2>{round.title}</h2>
        <Status status={round.status} />
      </div>
      <div className="facts">
        <div>
          <small>Срок подачи</small>
          <p>{dateTime(round.deadline)}</p>
        </div>
        <div>
          <small>Минимум рецензий</small>
          <p>{round.min_reviews}</p>
        </div>
        <div>
          <small>Дней на подтверждение</small>
          <p>{round.confirmation_days ?? 'Не задано'}</p>
        </div>
      </div>
      <div className="tags">
        {round.criteria.map((c) => (
          <span key={c}>{c}</span>
        ))}
      </div>
      {can(user, 'proposal.manage', round.edition_id) && (
        <Link to={'/proposals?role=coordinator&round=' + round.id}>
          Заявки этой конференции <ArrowRight size={17} />
        </Link>
      )}
      {action.error && (
        <p className="error" role="alert">
          {action.error}
        </p>
      )}
      {manage && (!round.confirmation_days || !!round.pending_deadlines) && (
        <form
          className="actions"
          onSubmit={(event) => {
            event.preventDefault();
            const confirmation_days = Number(new FormData(event.currentTarget).get('days'));
            void action.run(async () => {
              await api('/api/rounds/' + round.id + '/confirmation-days', 'PUT', { confirmation_days });
              refresh();
            });
          }}
        >
          {!!round.pending_deadlines && (
            <p className="notice">
              У принятых докладов без срока ({round.pending_deadlines}) отсчёт начнётся с момента сохранения.
              Уже назначенные даты сохранятся.
            </p>
          )}
          <label>
            Дней на подтверждение
            <input
              type="number"
              min={1}
              max={36500}
              name="days"
              defaultValue={round.confirmation_days || undefined}
              required
            />
          </label>
          <button className="btn" disabled={action.busy}>
            Сохранить
          </button>
        </form>
      )}
      {manage && round.status === 'open' && (
        <div className="actions">
          {confirm ? (
            <>
              <p>Подача новых заявок прекратится. Снова открыть приём нельзя.</p>
              <button
                className="btn danger"
                disabled={action.busy}
                onClick={() =>
                  action.run(async () => {
                    await api('/api/rounds/' + round.id + '/close', 'POST');
                    refresh();
                  })
                }
              >
                Закрыть сейчас
              </button>
              <button className="btn" onClick={() => setConfirm(false)}>
                Отмена
              </button>
            </>
          ) : (
            <button className="btn" onClick={() => setConfirm(true)}>
              Закрыть приём
            </button>
          )}
        </div>
      )}
    </article>
  );
}
