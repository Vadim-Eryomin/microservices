import { Link, useNavigate } from 'react-router-dom';
import { ArrowLeft, ArrowRight, Plus, X } from 'lucide-react';
import { useState } from 'react';
import { api, can, useAction, useLoad, useUser, type Edition, type Round } from './api';
import { Failure, Loading } from './ui';
import { useUnsavedChanges } from './navigation';

export function RoundForm({ rounds, refresh }: { rounds: Round[]; refresh: () => void }) {
  const user = useUser();
  const catalog = useLoad<Edition[]>('/api/catalog');
  const navigate = useNavigate();
  const action = useAction();
  const [dirty, setDirty] = useState(false);
  const guard = useUnsavedChanges(dirty);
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
          onChange={() => setDirty(true)}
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
              guard.saved();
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
