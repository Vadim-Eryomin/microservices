import React from 'react';
import ReactDOM from 'react-dom/client';
import { Admin, Resource } from 'react-admin';
import { createBrowserRouter, RouterProvider } from 'react-router-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import { dataProvider } from './provider';
import { authProvider } from './auth';
import { RoundList, RoundCreate, RoundShow } from './rounds';
import { ProposalList, ProposalShow } from './proposals';
import { GroupCreate, GroupEdit, GroupList, GroupShow } from './groups';
import { PublicPage, RegisterPage } from './public';
import { Dashboard } from './dashboard';
import { AppLayout, LoginPage } from './layout';
import './styles.css';

function App() {
  return (
    <Admin
      title="CFP · Отбор докладов"
      disableTelemetry
      theme={adminTheme}
      darkTheme={adminTheme}
      dataProvider={dataProvider}
      authProvider={authProvider}
      dashboard={Dashboard}
      layout={AppLayout}
      loginPage={LoginPage}
    >
      <Resource name="rounds" list={RoundList} create={RoundCreate} show={RoundShow} options={{ label: 'Раунды' }} />
      <Resource name="proposals" list={ProposalList} show={ProposalShow} options={{ label: 'Заявки' }} />
      <Resource name="groups" list={GroupList} create={GroupCreate} edit={GroupEdit} show={GroupShow} options={{ label: 'Группы и доступ' }} />
    </Admin>
  );
}

const adminTheme = createTheme({ palette: { mode: 'light', primary: { main: '#315fc4' }, secondary: { main: '#6849b5' }, background: { default: '#f5f7fb', paper: '#ffffff' }, text: { primary: '#17243b', secondary: '#61718a' } }, typography: { fontFamily: 'Inter, system-ui, sans-serif', button: { textTransform: 'none', fontWeight: 650 } }, shape: { borderRadius: 12 }, components: { MuiButton: { defaultProps: { disableElevation: true } }, MuiPaper: { styleOverrides: { rounded: { borderRadius: 14 } } } } });
const publicTheme = adminTheme;
const router = createBrowserRouter([
  { path: '/public', element: <ThemeProvider theme={publicTheme}><PublicPage /></ThemeProvider> },
  { path: '/register', element: <ThemeProvider theme={publicTheme}><RegisterPage /></ThemeProvider> },
  { path: '*', element: <App /> },
]);
ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode><RouterProvider router={router} /></React.StrictMode>,
);
