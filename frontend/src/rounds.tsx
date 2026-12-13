import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeft, ArrowRight, CalendarDays, Plus, X } from 'lucide-react';
import { useState } from 'react';
import { api, can, dateTime, useAction, useLoad, useUser, type Edition, type Round } from './api';
import { Failure, Loading, Status } from './ui';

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

function RoundForm({ rounds, refresh }: { rounds: Round[]; refresh: () => void }) {
  const user = useUser();
  const catalog = useLoad<Edition[]>('/api/catalog');
  const navigate = useNavigate();
  const action = useAction();
  const [criteria, setCriteria] = useState(['']);
  const [code, select] = useState('');
  const grants = user.permissions.filter((p) => p.name === 'round.manage').map((p) => p.edition_id);
  const editions = Array.from(new Set([...(catalog.data || []).map((r) => r.edition_id), ...grants])).filter(
    (id) => id !== '*' && can(user, 'round.manage', id) && !rounds.some((r) => r.edition_id === id),
  );
  if (catalog.error) return <Failure error={catalog.error} retry={catalog.retry} />;
  if (!catalog.data) return <Loading />;
  const known = catalog.data.find((e) => e.edition_id === code);
  return (
    <section className="narrow stack">
      <Link className="back" to="/rounds">
        <ArrowLeft size={17} />
        Раунды
      </Link>
      <h1>Новый раунд отбора</h1>
      {!editions.length && !grants.includes('*') ? (
        <div className="panel">
          Для всех доступных выпусков раунды уже созданы. Попросите администратора назначить вас организатором
          следующего выпуска.
        </div>
      ) : (
        <form
          className="panel stack"
          onSubmit={(event) => {
            event.preventDefault();
            const form = new FormData(event.currentTarget);
            void action.run(async () => {
              const result = await api<Round>('/api/rounds', 'POST', {
                edition_id: code === '*' ? String(form.get('edition_id')).trim() : code,
                title: known?.title || form.get('title'),
                deadline: new Date(String(form.get('deadline'))).toISOString(),
                min_reviews: Number(form.get('min_reviews')),
                confirmation_days: Number(form.get('confirmation_days')),
                criteria: criteria.map((c) => c.trim()),
              });
              refresh();
              navigate('/rounds/' + result.id + '/show');
            });
          }}
        >
          <label>
            Конференция
            <select value={code} required onChange={(e) => select(e.target.value)}>
              <option value="">Выберите выпуск</option>
              {editions.map((id) => (
                <option key={id} value={id}>
                  {catalog.data?.find((e) => e.edition_id === id)?.title || id}
                </option>
              ))}
              {grants.includes('*') && <option value="*">Другой выпуск</option>}
            </select>
          </label>
          {code === '*' && (
            <label>
              Код выпуска
              <input name="edition_id" maxLength={120} required />
            </label>
          )}
          {!!code && !known && (
            <label>
              Название конференции
              <input name="title" maxLength={180} required />
            </label>
          )}
          <label>
            Конец приёма заявок
            <input type="datetime-local" name="deadline" required />
            <small>Часовой пояс устройства — {Intl.DateTimeFormat().resolvedOptions().timeZone}</small>
          </label>
          <div className="pair">
            <label>
              Минимум рецензий
              <input name="min_reviews" type="number" min={1} max={100} required />
            </label>
            <label>
              Дней на подтверждение
              <input name="confirmation_days" type="number" min={1} max={36500} required />
              <small>От публикации решения</small>
            </label>
          </div>
          <div className="stack">
            <h3>Критерии оценки</h3>
            {criteria.map((criterion, i) => (
              <div className="criterion" key={i}>
                <input
                  required
                  maxLength={120}
                  aria-label={'Критерий ' + (i + 1)}
                  value={criterion}
                  placeholder="Например, практическая польза"
                  onChange={(event) =>
                    setCriteria(criteria.map((c, n) => (i === n ? event.target.value : c)))
                  }
                />
                {criteria.length > 1 && (
                  <button
                    type="button"
                    className="icon-btn"
                    aria-label="Убрать критерий"
                    onClick={() => setCriteria(criteria.filter((_, n) => n !== i))}
                  >
                    <X />
                  </button>
                )}
              </div>
            ))}
            {criteria.length < 40 && (
              <button className="btn text" type="button" onClick={() => setCriteria([...criteria, ''])}>
                <Plus />
                Добавить критерий
              </button>
            )}
          </div>
          <p className="notice">
            После открытия критерии и сроки фиксируются. Для каждого выпуска можно создать один раунд.
          </p>
          {action.error && (
            <p role="alert" className="error">
              {action.error}
            </p>
          )}
          <button className="btn primary" disabled={action.busy}>
            Открыть приём заявок <ArrowRight />
          </button>
        </form>
      )}
    </section>
  );
}
