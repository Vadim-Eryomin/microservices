import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ArrowRight, Check, ChevronRight, Files, Plus, RotateCw, Search, Users } from 'lucide-react';
import { can, dateTime, useLoad, useUser, type Round } from './api';
import { Failure, Loading, Status } from './ui';
import { ReviewerNotifications } from './reviewer-notifications';

type Summary = {
  id: string;
  round_id: string;
  edition_id: string;
  title: string;
  conference: string;
  status: string;
  version: number;
  role: string;
  speaker_name: string;
  reviewed?: number;
  invalid_review?: boolean;
  confirmation_deadline?: string;
};
const roles = [
  {
    id: 'speaker',
    permission: 'proposal.submit',
    label: 'Мои доклады',
    empty: 'Вы ещё не создали заявку. Выберите конференцию, чтобы начать черновик.',
  },
  {
    id: 'reviewer',
    permission: 'review.assignment.view',
    label: 'Мне на оценку',
    empty: 'Организаторы пока не назначили вам заявок на рецензию.',
  },
  {
    id: 'coordinator',
    permission: 'proposal.manage',
    label: 'Отбор докладов',
    empty: 'Здесь появятся заявки, которые спикеры отправят на отбор.',
  },
];
const nextSteps: Record<string, string> = {
  draft: 'Заполните и отправьте заявку',
  revision_requested: 'Внесите правки',
  accepted: 'Подтвердите участие',
};
export function ProposalList() {
  const user = useUser();
  const [params, setParams] = useSearchParams();
  const [query, search] = useState('');
  const [refresh, setRefresh] = useState(0);
  const available = roles.filter((r) => can(user, r.permission));
  const role = available.find((r) => r.id === params.get('role')) || available[0];
  const result = useLoad<Summary[]>('/api/proposals' + (role ? '?role=' + role.id : ''));
  const admin = can(user, 'identity.groups.manage', '*');
  const open = can(user, 'round.manage');
  const speaker = role?.id === 'speaker';
  const reviewer = role?.id === 'reviewer';
  const filter = query.toLowerCase().trim();
  const roundId = params.get('round');
  // Use the entire list before search filters so the second acceptance cannot be hidden by a query.
  const activeByRound = new Map<string, number>();
  if (speaker) {
    for (const item of result.data ?? []) {
      if (item.status === 'accepted' || item.status === 'confirmed') {
        activeByRound.set(item.round_id, (activeByRound.get(item.round_id) ?? 0) + 1);
      }
    }
  }
  const items = result.data?.filter(
    (p) =>
      (!roundId || p.round_id === roundId) &&
      [p.title, p.conference, p.speaker_name].join(' ').toLowerCase().includes(filter),
  );
  return (
    <div className="stack">
      <div className="section-title">
        <h1>{available.length === 1 ? role.label : 'Заявки'}</h1>
        <div className="actions">
          {role && (
            <button
              className="icon-btn"
              onClick={() => {
                result.retry();
                setRefresh((n) => n + 1);
              }}
              title="Обновить список"
              aria-label="Обновить список"
            >
              <RotateCw />
            </button>
          )}
          {(speaker || !role) && (
            <Link className="btn primary" to="/#conferences">
              <Plus />
              Подать заявку
            </Link>
          )}
          {role?.id === 'coordinator' && open && (
            <Link className="btn primary" to="/rounds">
              К раундам <ArrowRight />
            </Link>
          )}
        </div>
      </div>
      {can(user, 'review.assignment.view') && <ReviewerNotifications refresh={refresh} />}
      {!role ? (
        <div className="panel blank">
          <span className="blank-icon">{admin ? <Users /> : <Files />}</span>
          <div>
            <h2>{admin ? 'Настройте группы конференции' : 'Начните с выбора конференции'}</h2>
            <p className="muted">
              {admin
                ? 'Создайте группу организаторов и добавьте участников по почте. Для управления раундами добавьте в неё и себя.'
                : 'Нажмите «Подать заявку» у подходящей конференции, чтобы запросить доступ спикера. Для рецензирования нужно приглашение организатора.'}
            </p>
          </div>
          {admin && (
            <Link className="btn" to="/groups">
              К группам
            </Link>
          )}
          {open && (
            <Link className="btn" to="/rounds">
              К раундам
            </Link>
          )}
        </div>
      ) : (
        <>
          <div className="section-title">
            {available.length > 1 && (
              <div className="tabs">
                {available.map((r) => (
                  <button
                    key={r.id}
                    aria-pressed={r.id === role.id}
                    onClick={() => {
                      search('');
                      setParams({ role: r.id });
                    }}
                  >
                    {r.label}
                  </button>
                ))}
              </div>
            )}
            {roundId && <Link to="/proposals?role=coordinator">Все конференции</Link>}
            {!!result.data?.length && (
              <label className="search">
                <Search size={18} />
                <input
                  aria-label="Поиск заявок"
                  type="search"
                  placeholder="Поиск заявок"
                  value={query}
                  onChange={(e) => search(e.target.value)}
                />
              </label>
            )}
          </div>
          {result.error ? (
            <Failure error={result.error} retry={result.retry} />
          ) : !items ? (
            <Loading />
          ) : !items.length ? (
            <div className="panel blank">
              <span className="blank-icon">
                <Files />
              </span>
              <div>
                <h3>{query ? 'Ничего не найдено' : 'Заявок пока нет'}</h3>
                <p className="muted">{query ? 'Попробуйте другую формулировку.' : role.empty}</p>
              </div>
            </div>
          ) : (
            <div className="panel listing">
              {items.map((p) => (
                <Link className="list-item" key={p.id} to={'/proposals/' + p.id + '/show?role=' + p.role}>
                  <div className="grow">
                    <small>
                      {p.conference} · Версия {p.version}
                    </small>
                    <h3>{p.title || 'Без названия'}</h3>
                    {!speaker && <span className="muted">{p.speaker_name}</span>}
                    {speaker &&
                    ['accepted', 'confirmed'].includes(p.status) &&
                    (activeByRound.get(p.round_id) ?? 0) > 1 ? (
                      <p className="follow">Комитет уточняет, какой доклад оставить</p>
                    ) : (
                      speaker &&
                      nextSteps[p.status] && (
                        <p className="follow">
                          {nextSteps[p.status]}
                          {p.status === 'accepted' &&
                            p.confirmation_deadline &&
                            ' до ' + dateTime(p.confirmation_deadline)}
                        </p>
                      )
                    )}
                    {reviewer && !!p.reviewed && (
                      <span className="follow">
                        <Check size={16} />
                        Оценено
                      </span>
                    )}
                    {reviewer && p.invalid_review && (
                      <span className="follow">
                        {p.status === 'in_review' && can(user, 'review.submit', p.edition_id)
                          ? 'Исправьте рецензию'
                          : 'Рецензия не засчитана'}
                      </span>
                    )}
                  </div>
                  <Status status={p.status} />
                  <ChevronRight size={20} />
                </Link>
              ))}
            </div>
          )}
        </>
      )}
      {(!role || speaker) && <RequestedRounds />}
    </div>
  );
}

function RequestedRounds() {
  const requests = useLoad<string[]>('/auth/access-requests');
  const rounds = useLoad<Round[]>('/api/public/rounds');
  if (requests.error) return <Failure error={requests.error} retry={requests.retry} />;
  if (!requests.data?.length) return null;
  if (rounds.error) return <Failure error={rounds.error} retry={rounds.retry} />;
  const pending = rounds.data?.filter((r) => requests.data?.includes(r.edition_id));
  if (!pending?.length) return null;
  return (
    <section className="panel stack">
      <h2>Запросы на доступ</h2>
      {pending.map((r) => (
        <a className="list-item" key={r.id} href={'/rounds/' + r.id + '/apply'}>
          <strong className="grow">{r.title}</strong>
          <span>Проверить доступ</span>
          <ChevronRight />
        </a>
      ))}
    </section>
  );
}
