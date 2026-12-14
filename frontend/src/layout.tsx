import { useEffect, useState } from 'react';
import { CalendarRange, Files, LogOut, Menu, Users, X } from 'lucide-react';
import { Link, Navigate, NavLink, Outlet, useLocation } from 'react-router-dom';
import { api, can, loggedIn, Session, signOut, useLoad, type User } from './api';
import { Failure, Loading, Logo } from './ui';
import { DirtyForms, useNavigationGuard } from './navigation';

export function AccountLayout() {
  const [expired, setExpired] = useState(false);
  const location = useLocation();
  useEffect(() => {
    const handle = () => setExpired(true);
    window.addEventListener('session-expired', handle);
    return () => window.removeEventListener('session-expired', handle);
  }, []);
  if (!loggedIn())
    return (
      <Navigate
        to={
          '/login?next=' +
          encodeURIComponent(location.pathname + location.search) +
          (expired ? '&expired=1' : '')
        }
        replace
      />
    );
  return <Workspace key={location.pathname} />;
}

function Workspace() {
  const { data: user, error, retry } = useLoad<User>('/api/session');
  const { forms, discardAll } = useNavigationGuard();
  const [open, setOpen] = useState(false);
  const [leaving, setLeaving] = useState(false);
  async function logout() {
    if (!discardAll()) return;
    setLeaving(true);
    try {
      await api('/auth/logout', 'POST');
    } catch (reason) {
      if (loggedIn())
        window.alert(
          'Сервер не подтвердил выход. Сеанс удалён из этой вкладки. ' +
            (reason instanceof Error ? reason.message : ''),
        );
    } finally {
      signOut();
      window.location.replace('/');
    }
  }
  const { pathname } = useLocation();
  useEffect(() => {
    setOpen(false);
  }, [pathname]);
  if (error)
    return (
      <main className="wrap page">
        <Failure error={error} retry={retry} />
      </main>
    );
  if (!user) return <Loading />;
  const admin = can(user, 'identity.groups.manage', '*');
  const rounds = can(user, 'round.manage') || can(user, 'proposal.manage');
  const forbidden =
    (pathname.startsWith('/groups') && !admin) ||
    (pathname.startsWith('/rounds') && !pathname.endsWith('/apply') && !rounds);
  return (
    <Session.Provider value={user}>
      <header className="top">
        <div className="wrap bar">
          <Logo />
          <button
            className="btn icon hamburger"
            aria-label="Меню"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
          >
            {open ? <X /> : <Menu />}
          </button>
          <nav className={'workspace-nav ' + (open ? 'opened' : '')} aria-label="Личный кабинет">
            <NavLink to="/proposals">
              <Files />
              Заявки
            </NavLink>
            {rounds && (
              <NavLink to="/rounds">
                <CalendarRange />
                Раунды
              </NavLink>
            )}
            {admin && (
              <NavLink to="/groups">
                <Users />
                Группы и доступ
              </NavLink>
            )}
            <div className="user">
              <span className="avatar">{user.display_name.slice(0, 1)}</span>
              <strong title={user.email}>{user.display_name}</strong>
              <button
                className="icon-btn"
                aria-label="Выйти"
                title="Выйти"
                onClick={logout}
                disabled={leaving}
              >
                <LogOut />
              </button>
            </div>
          </nav>
        </div>
      </header>
      <main className="wrap page">
        {forbidden ? (
          <div className="panel stack">
            <h1>Доступ ограничен</h1>
            <p>Обратитесь к администратору конференции.</p>
            <Link to="/proposals">К заявкам</Link>
          </div>
        ) : (
          <DirtyForms.Provider value={forms}>
            <Outlet />
          </DirtyForms.Provider>
        )}
      </main>
    </Session.Provider>
  );
}
