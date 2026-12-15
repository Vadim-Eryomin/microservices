import { ArrowDown, ArrowRight, CalendarDays, CheckCircle2, ChevronRight, Search, X } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api, can, dateTime, loggedIn, useAction, useLoad, useUser, type Round } from './api';
import { Microphone, Motif } from './artwork';
import { Failure, Loading, Logo } from './ui';

function SiteHeader() {
  return (
    <header className="top">
      <div className="wrap bar">
        <Logo />
        <nav className="guest-nav" aria-label="Навигация">
          <a href="#conferences">Конференции</a>
          <a href="#guide">Как подать заявку</a>
        </nav>
        <div className="guest-actions">
          {loggedIn() ? (
            <Link to="/proposals" className="btn primary">
              Личный кабинет <ArrowRight />
            </Link>
          ) : (
            <>
              <Link className="btn text" to="/login">
                Войти
              </Link>
              <Link className="btn primary" to="/register">
                Регистрация
              </Link>
            </>
          )}
        </div>
      </div>
    </header>
  );
}

export function PublicPage() {
  const { data: rounds, error, retry } = useLoad<Round[]>('/api/public/rounds');
  const [query, setQuery] = useState('');
  const filtered = rounds?.filter((r) => r.title.toLowerCase().includes(query.trim().toLowerCase()));
  return (
    <>
      <SiteHeader />
      <main className="wrap home">
        <section className="hero">
          <div className="hero-copy">
            <h1>
              Выступите на
              <br />
              <em>конференции</em>
            </h1>
            <p>
              Выберите событие, предложите тему доклада и&nbsp;следите за решением комитета в&nbsp;личном
              кабинете.
            </p>
            <a className="btn primary" href={rounds?.length === 0 ? '#guide' : '#conferences'}>
              {rounds?.length === 0 ? 'Как подать заявку' : 'Выбрать конференцию'} <ArrowDown />
            </a>
          </div>
          <Microphone />
        </section>
        <section className="events" id="conferences">
          <div className="section-title">
            <h2>Открыт приём заявок {rounds && <span className="count">{rounds.length}</span>}</h2>
            {!!rounds?.length && (
              <label className="search">
                <Search size={19} />
                <input
                  aria-label="Поиск конференций"
                  placeholder="Поиск конференций"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
                {query && (
                  <button className="icon-btn" aria-label="Очистить поиск" onClick={() => setQuery('')}>
                    <X />
                  </button>
                )}
              </label>
            )}
          </div>
          {error ? (
            <Failure error={error} retry={retry} />
          ) : !rounds ? (
            <Loading />
          ) : !rounds.length ? (
            <div className="panel blank">
              <span className="blank-icon">
                <CalendarDays />
              </span>
              <div>
                <h3>Сейчас нет открытых конференций</h3>
                <p className="muted">
                  Когда организаторы откроют приём, здесь появятся сроки и критерии отбора.
                </p>
              </div>
              <button className="btn" onClick={retry}>
                Обновить
              </button>
            </div>
          ) : !filtered?.length ? (
            <div className="panel blank">
              <p>По этому запросу ничего не нашлось.</p>
              <button className="btn" onClick={() => setQuery('')}>
                Сбросить поиск
              </button>
            </div>
          ) : (
            <div className="conference-list">
              {filtered.map((round) => (
                <article key={round.id} className="event panel">
                  <Motif index={rounds.indexOf(round)} />
                  <div className="event-data">
                    <h3>{round.title}</h3>
                    <p className="deadline">
                      <CalendarDays size={17} />
                      До {dateTime(round.deadline)}
                    </p>
                    <details>
                      <summary>
                        Критерии отбора <ChevronRight size={16} />
                      </summary>
                      <ul>
                        {round.criteria.map((c) => (
                          <li key={c}>{c}</li>
                        ))}
                      </ul>
                    </details>
                  </div>
                  <Link className="btn" to={'/rounds/' + round.id + '/apply'}>
                    Подать заявку <ArrowRight />
                  </Link>
                </article>
              ))}
            </div>
          )}
        </section>
        <section id="guide" className="guide">
          <h2>Как подать заявку</h2>
          <ol>
            {[
              [
                'Выберите конференцию',
                'Посмотрите условия отбора. Войдите в аккаунт или зарегистрируйтесь. Если нужен доступ, отправьте запрос организатору.',
              ],
              [
                'Опишите доклад',
                'Сохраните черновик, заполните обязательные поля и отправьте заявку до конца приёма.',
              ],
              [
                'Узнайте решение',
                'Отвечайте на вопросы комитета в карточке доклада. Если заявку примут, подтвердите участие в указанный срок.',
              ],
            ].map(([title, text]) => (
              <li key={title}>
                <h3>{title}</h3>
                <p>{text}</p>
              </li>
            ))}
          </ol>
        </section>
      </main>
      <footer className="wrap">
        <Logo />
        <a href="#conferences">К конференциям</a>
      </footer>
    </>
  );
}

export function ApplicationGate({ children }: { children: (round: Round) => ReactNode }) {
  const { rid } = useParams();
  const user = useUser();
  const rounds = useLoad<Round[]>('/api/public/rounds');
  if (rounds.error) return <Failure error={rounds.error} retry={rounds.retry} />;
  if (!rounds.data) return <Loading />;
  const round = rounds.data.find((r) => r.id === rid);
  if (!round)
    return (
      <section className="panel stack">
        <h1>Приём завершён</h1>
        <Link to="/">Выбрать другую конференцию</Link>
      </section>
    );
  if (can(user, 'proposal.submit', round.edition_id)) return <>{children(round)}</>;
  return <RequestAccess round={round} />;
}

function RequestAccess({ round }: { round: Round }) {
  const { data, error, retry } = useLoad<string[]>('/auth/access-requests');
  const action = useAction();
  if (error) return <Failure error={error} retry={retry} />;
  if (!data) return <Loading />;
  const sent = data.includes(round.edition_id);
  return (
    <div className="narrow panel stack">
      <p className="muted">{round.title}</p>
      <h1>{sent ? 'Запрос отправлен' : 'Нужен доступ спикера'}</h1>
      <p>
        {sent
          ? 'Администратор получил запрос. Когда он добавит вас в группу спикеров, вы сможете заполнить заявку.'
          : 'Попросите администратора добавить вас в группу спикеров этой конференции. Он увидит ваше имя и адрес почты.'}
      </p>
      <p>Приём до {dateTime(round.deadline)}</p>
      {action.error && (
        <p className="error" role="alert">
          {action.error}
        </p>
      )}
      <div className="actions">
        {sent ? (
          <button className="btn primary" onClick={() => window.location.reload()}>
            Проверить доступ
          </button>
        ) : (
          <button
            className="btn primary"
            disabled={action.busy}
            onClick={() =>
              action.run(async () => {
                await api('/auth/access-requests', 'POST', { edition_id: round.edition_id });
                retry();
              })
            }
          >
            <CheckCircle2 />
            Запросить доступ
          </button>
        )}
        <Link className="btn" to="/proposals">
          Мои заявки
        </Link>
      </div>
    </div>
  );
}
