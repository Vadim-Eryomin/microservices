import { lazy, Suspense, useEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, createRoutesFromElements, Route, Link, Outlet, RouterProvider, useLocation } from 'react-router-dom';
import { PublicPage, AuthPage, ApplicationGate } from './public';
import { Loading } from './ui';
import { AccountLayout } from './layout';
import { ProposalList } from './dashboard';
import '@fontsource-variable/manrope';
import './styles.css';

const Groups = lazy(() => import('./groups'));
const Rounds = lazy(() => import('./rounds'));
const NewProposal = lazy(() => import('./proposals').then((m) => ({ default: m.NewProposal })));
const ProposalShow = lazy(() => import('./proposals').then((m) => ({ default: m.ProposalShow })));

function App() {
  const { pathname, hash } = useLocation();
  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView();
    else window.scrollTo(0, 0);
    const title = document.querySelector('h1')?.textContent;
    document.title = title ? title + ' · Секция' : 'Секция · Отбор докладов';
  }, [pathname, hash]);
  return (
    <Suspense fallback={<Loading />}>
      <Outlet />
    </Suspense>
  );
}

const router = createBrowserRouter(
  createRoutesFromElements(
    <Route element={<App />}>
        <Route path="/" element={<PublicPage />} />
        <Route path="/public" element={<PublicPage />} />
        <Route path="/login" element={<AuthPage register={false} key="login" />} />
        <Route path="/register" element={<AuthPage register key="register" />} />
        <Route element={<AccountLayout />}>
          <Route path="/proposals" element={<ProposalList />} />
          <Route path="/proposals/:pid/show" element={<ProposalShow />} />
          <Route
            path="/rounds/:rid/apply"
            element={<ApplicationGate>{(round) => <NewProposal round={round} />}</ApplicationGate>}
          />
          <Route path="/rounds/*" element={<Rounds />} />
          <Route path="/groups/*" element={<Groups />} />
        </Route>
        <Route
          path="*"
          element={
            <main className="wrap page stack">
              <h1>Страница не найдена</h1>
              <Link to="/">К конференциям</Link>
            </main>
          }
        />
    </Route>
  )
);

createRoot(document.getElementById('root')!).render(<RouterProvider router={router} />);
