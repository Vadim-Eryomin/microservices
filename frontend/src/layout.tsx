import { AppBar, Layout, Logout, Menu, MenuItemLink, UserMenu, useLogin, usePermissions, type AppBarProps, type LayoutProps } from 'react-admin';
import { Alert, Box, Button, Chip, SvgIcon, TextField, Typography } from '@mui/material';
import { useState } from 'react';

function TopBar(props: AppBarProps) {
  return (
    <AppBar {...props} color="inherit" elevation={0} userMenu={<UserMenu><Logout /></UserMenu>}>
      <Box sx={{ display: 'flex', alignItems: 'center', width: '100%', gap: 1.5 }}>
        <Box className="brand-mark">C</Box>
        <Box sx={{ ml: 1.5, flexGrow: 1 }}>
          <Typography variant="subtitle1" sx={{ fontWeight: 800, lineHeight: 1.1 }}>CONFERENCE CFP</Typography>
          <Typography variant="caption" color="text.secondary" sx={{ display: { xs: 'none', sm: 'block' } }}>Рабочее пространство программного комитета</Typography>
        </Box>
        <Chip size="small" label="Рабочее пространство" color="primary" variant="outlined" sx={{ display: { xs: 'none', md: 'inline-flex' } }} />
      </Box>
    </AppBar>
  );
}

export function AppLayout(props: LayoutProps) {
  return <Layout {...props} appBar={TopBar} menu={AccessMenu} />;
}

function AccessMenu() {
  const { permissions } = usePermissions();
  const canManageGroups = Array.isArray(permissions) && permissions.some((item: any) => item.name === 'identity.groups.manage' && item.edition_id === '*');
  return <Menu>
    <MenuItemLink to="/" primaryText="Обзор" leftIcon={<SvgIcon><path d="M3 3h8v8H3zm10 0h8v5h-8zm0 7h8v11h-8zM3 13h8v8H3z" /></SvgIcon>} />
    <MenuItemLink to="/rounds" primaryText="Раунды отбора" leftIcon={<SvgIcon><path d="M19 4h-1V2h-2v2H8V2H6v2H5a2 2 0 0 0-2 2v14h18V6a2 2 0 0 0-2-2zm0 14H5V9h14z" /></SvgIcon>} />
    <MenuItemLink to="/proposals" primaryText="Заявки" leftIcon={<SvgIcon><path d="M6 2h8l5 5v15H6zm7 1.5V8h4.5zM8 12v2h9v-2zm0 4v2h9v-2z" /></SvgIcon>} />
    {canManageGroups && <MenuItemLink to="/groups" primaryText="Группы и доступ" leftIcon={<SvgIcon><path d="M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zm0 2c-4 0-7 2-7 4v2h14v-2c0-2-3-4-7-4z" /></SvgIcon>} />}
  </Menu>;
}

export function LoginPage() {
  const login = useLogin();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function submit(event: React.FormEvent) {
    event.preventDefault(); setError(''); setBusy(true);
    try { await login({ email, password }); }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Не удалось войти. Проверьте email и пароль.'); }
    finally { setBusy(false); }
  }
  return <Box className="login-shell"><Box className="login-aside"><Box className="brand-mark">C</Box><Typography variant="h3" sx={{ fontWeight: 800 }}>Отбор<br />докладов</Typography><Typography sx={{ opacity: .7, maxWidth: 340 }}>Управляйте раундами, рецензированием и решениями программного комитета.</Typography><Chip label="Группы и права привязаны к выпуску" sx={{ mt: 3, color: 'white', borderColor: 'rgba(255,255,255,.25)' }} variant="outlined" /></Box><Box className="login-card"><Typography variant="overline" color="primary">ПРОГРАММНЫЙ КОМИТЕТ</Typography><Typography variant="h4" sx={{ fontWeight: 800, mb: 1 }}>Войти в панель</Typography><Typography color="text.secondary" sx={{ mb: 3 }}>Войдите по email и паролю.</Typography>{error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}<LoginForm email={email} setEmail={setEmail} password={password} setPassword={setPassword} onSubmit={submit} busy={busy} /><Typography color="text.secondary" sx={{ mt: 2 }}>Нет аккаунта? <a href="/register">Зарегистрироваться</a></Typography><Typography color="text.secondary" sx={{ mt: 1 }}>Ищете открытые раунды? <a href="/public">Публичная страница</a></Typography></Box></Box>;
}

function LoginForm({ email, setEmail, password, setPassword, onSubmit, busy }: { email: string; setEmail: (value: string) => void; password: string; setPassword: (value: string) => void; onSubmit: (event: React.FormEvent) => void; busy: boolean }) {
  return <Box component="form" onSubmit={onSubmit}>
    <TextField autoFocus label="Email" type="email" value={email} onChange={event => setEmail(event.target.value)} fullWidth required />
    <TextField label="Пароль" type="password" value={password} onChange={event => setPassword(event.target.value)} fullWidth required sx={{ mt: 2 }} />
    <Button type="submit" variant="contained" size="large" fullWidth sx={{ mt: 2 }} disabled={busy}>{busy ? 'Входим…' : 'Войти'}</Button>
  </Box>;
}
