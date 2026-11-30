import { useEffect, useState } from 'react';
import { Alert, Box, Button, Card, CardContent, Chip, Stack, Typography } from '@mui/material';
import { publicRequest } from './provider';
import { identityRequest } from './provider';

type Round = { id: string; edition_id: string; deadline: string; criteria: string[]; status: string };

export function PublicPage() {
  const [rounds, setRounds] = useState<Round[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  useEffect(() => {
    publicRequest('/public/rounds').then(setRounds).catch((reason: unknown) => setError(reason instanceof Error ? reason.message : 'Не удалось загрузить раунды')).finally(() => setLoading(false));
  }, []);
  return <Box className="public-shell">
    <Box className="public-header"><Box className="brand-mark">C</Box><Typography variant="subtitle1" sx={{ fontWeight: 800, flexGrow: 1 }}>CONFERENCE CFP</Typography><Button href="/login">Войти</Button><Button href="/register" variant="contained">Регистрация</Button></Box>
    <Box className="public-hero"><Typography variant="overline" color="primary">CALL FOR PAPERS · ПЛАТФОРМА КОНФЕРЕНЦИЙ</Typography><Typography component="h1" className="public-title">Идеи, которым стоит прозвучать</Typography><Typography variant="h6" color="text.secondary" sx={{ maxWidth: 620, fontWeight: 400, lineHeight: 1.6 }}>Находите открытые раунды отбора, знакомьтесь с критериями и предлагайте свои доклады.</Typography><Button href="#rounds" variant="contained" size="large" sx={{ mt: 3 }}>Посмотреть раунды</Button></Box>
    <Box sx={{ maxWidth: 1100, mx: 'auto', px: 3, pb: 8 }}>
      <Stack id="rounds" direction={{ xs: 'column', sm: 'row' }} justifyContent="space-between" alignItems={{ xs: 'flex-start', sm: 'center' }} spacing={2} sx={{ mb: 3 }}><Box><Typography variant="overline" color="primary">АКТУАЛЬНЫЙ ОТБОР</Typography><Typography variant="h4" sx={{ fontWeight: 800 }}>Открытые раунды</Typography><Typography color="text.secondary">Информация доступна без входа в аккаунт.</Typography></Box><Chip label="Приём заявок" color="success" variant="outlined" /></Stack>
      {error && <Alert severity="error">{error}</Alert>}
      {loading && <Card><CardContent>Загружаем список…</CardContent></Card>}
      {!loading && !error && !rounds.length && <Card variant="outlined"><CardContent><Typography variant="h6">Сейчас нет открытых раундов</Typography><Typography color="text.secondary">Проверьте страницу позже или зарегистрируйтесь, чтобы подготовить профиль.</Typography></CardContent></Card>}
      <Stack spacing={2}>{rounds.map(round => <Card key={round.id} variant="outlined"><CardContent>
        <Typography variant="overline" color="primary">ВЫПУСК {round.edition_id}</Typography>
        <Typography variant="h5" sx={{ fontWeight: 800 }}>Приём заявок открыт</Typography>
        <Typography color="text.secondary" sx={{ my: 1 }}>Дедлайн: {new Date(round.deadline).toLocaleString('ru-RU')}</Typography>
        <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap">{round.criteria.map(criterion => <Chip key={criterion} label={criterion} size="small" />)}</Stack>
        <Button href="/register" sx={{ mt: 2 }}>Создать аккаунт</Button>
      </CardContent></Card>)}</Stack>
    </Box>
  </Box>;
}

export function RegisterPage() {
  const [displayName, setDisplayName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [bootstrapToken, setBootstrapToken] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function submit(event: React.FormEvent) {
    event.preventDefault(); setBusy(true); setError('');
    try {
      const data = await identityRequest('/register', 'POST', { display_name: displayName, email, password, ...(bootstrapToken ? { bootstrap_token: bootstrapToken } : {}) }, false);
      localStorage.setItem('cfp-access-token', data.access_token);
      window.location.href = '/';
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Не удалось создать аккаунт'); }
    finally { setBusy(false); }
  }
  return <Box className="register-shell"><Card className="register-card"><CardContent>
    <Box display="flex" alignItems="center" gap={1.5} mb={3}><Box className="brand-mark">C</Box><Typography variant="overline" color="primary">CONFERENCE CFP</Typography></Box>
    <Typography variant="h4" sx={{ fontWeight: 800 }}>Создать аккаунт</Typography><Typography color="text.secondary" sx={{ mb: 3 }}>Подтверждение email не требуется. Код администратора нужен только для первоначальной настройки системы; права доступа назначаются через группы выпуска.</Typography>
    {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
    <Box component="form" onSubmit={submit}>
      <Stack spacing={2}><label>Имя<input autoComplete="name" placeholder="Как к вам обращаться" value={displayName} onChange={event => setDisplayName(event.target.value)} required /></label>
        <label>Email<input type="email" autoComplete="email" placeholder="name@example.com" value={email} onChange={event => setEmail(event.target.value)} required /></label>
        <label>Пароль<input type="password" autoComplete="new-password" placeholder="Не менее 10 символов" value={password} onChange={event => setPassword(event.target.value)} minLength={10} required /></label>
        <label>Код первого администратора <span className="optional-label">· необязательно</span><input type="password" autoComplete="off" placeholder="Только для первоначальной настройки" value={bootstrapToken} onChange={event => setBootstrapToken(event.target.value)} /></label>
        <Button variant="contained" type="submit" disabled={busy}>{busy ? 'Создаём аккаунт…' : 'Зарегистрироваться'}</Button>
      </Stack>
    </Box>
    <Button href="/public" sx={{ mt: 2 }}>Вернуться на публичную страницу</Button>
  </CardContent></Card></Box>;
}
