import { useGetList, useDataProvider, useNotify, useRefresh, usePermissions } from 'react-admin';
import { Alert, Box, Button, Card, CardContent, Chip, Grid, Skeleton, Stack, Typography } from '@mui/material';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { dataProvider } from './provider';

export function Dashboard() {
  const rounds = useGetList('rounds', { pagination: { page: 1, perPage: 5 }, sort: { field: 'created_at', order: 'DESC' } });
  const proposals = useGetList('proposals', { pagination: { page: 1, perPage: 100 }, sort: { field: 'updated_at', order: 'DESC' } });
  const provider = useDataProvider() as typeof dataProvider;
  const notify = useNotify();
  const refresh = useRefresh();
  const navigate = useNavigate();
  const { permissions } = usePermissions();
  const [busy, setBusy] = useState(false);
  const list = proposals.data || [];
  const pending = list.filter(item => ['submitted', 'in_review', 'revision_pending'].includes(item.status)).length;
  const accepted = list.filter(item => ['accepted', 'confirmed'].includes(item.status)).length;
  const drafts = list.filter(item => item.status === 'draft').length;
  const latestRound = rounds.data?.[0];
  const can = (permission: string, edition?: string) => Array.isArray(permissions) && permissions.some((p: any) => p.name === permission && (p.edition_id === '*' || (edition && p.edition_id === edition)));

  async function command(path: string) {
    setBusy(true);
    try {
      const result = await provider.command(path, 'POST', path.includes('expire') ? { edition_id: latestRound?.edition_id } : undefined);
      notify(path.includes('expire') ? `Срок истёк: ${result.expired}` : `Событий обработано: ${result.length}`, { type: 'success' });
      refresh();
    } catch (error) { notify(error instanceof Error ? error.message : 'Команда не выполнена', { type: 'error' }); }
    finally { setBusy(false); }
  }

  return <Box className="dashboard-page">
    <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ justifyContent: 'space-between', alignItems: { md: 'center' }, mb: 3 }}>
      <Box><Typography variant="overline" color="primary">ОБЗОР ОТБОРА</Typography><Typography variant="h4" sx={{ fontWeight: 800 }}>Панель комитета</Typography><Typography color="text.secondary">Состояние заявок и ближайший раунд в одном месте.</Typography></Box>
      <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}>
        {latestRound && can('participation.expire', latestRound.edition_id) && <Button variant="outlined" disabled={busy} onClick={() => command('/confirmations/expire')}>Закрыть истёкшие подтверждения</Button>}
        {can('outbox.manage') && <Button variant="contained" disabled={busy} onClick={() => command('/outbox/drain')}>Обработать очередь событий</Button>}
      </Stack>
    </Stack>
    {(rounds.error || proposals.error) && <Alert severity="error" sx={{ mb: 3 }} action={<Button color="inherit" size="small" onClick={() => refresh()}>Повторить</Button>}>Не удалось загрузить данные панели.</Alert>}
    <Grid container spacing={2} sx={{ mb: 3 }}>
      <Grid size={{ xs: 12, sm: 6, md: 3 }}><StatCard label="Всего заявок" value={proposals.total ?? '—'} accent="blue" loading={proposals.isLoading} /></Grid>
      <Grid size={{ xs: 12, sm: 6, md: 3 }}><StatCard label="На рассмотрении" value={pending} accent="amber" loading={proposals.isLoading} /></Grid>
      <Grid size={{ xs: 12, sm: 6, md: 3 }}><StatCard label="Приняты / подтверждены" value={accepted} accent="green" loading={proposals.isLoading} /></Grid>
      <Grid size={{ xs: 12, sm: 6, md: 3 }}><StatCard label="Черновики" value={drafts} accent="purple" loading={proposals.isLoading} /></Grid>
    </Grid>
    <Grid container spacing={2}>
      <Grid size={{ xs: 12, md: 7 }}>
        <Card className="surface-card"><CardContent>
          <Stack direction="row" sx={{ justifyContent: 'space-between', alignItems: 'center', mb: 2 }}><Box><Typography variant="h6" sx={{ fontWeight: 800 }}>Последние заявки</Typography><Typography variant="body2" color="text.secondary">Откройте карточку, чтобы назначить рецензентов или принять решение.</Typography></Box><Button onClick={() => navigate('/proposals')}>Все заявки</Button></Stack>
          {proposals.isLoading ? <Skeleton height={110} /> : proposals.error ? null : !list.length ? <EmptyState text="Пока нет доступных заявок." /> : <Stack divider={<Box className="row-divider" />}>
            {list.slice(0, 6).map(item => <Box component="button" type="button" key={item.id} className="proposal-row" onClick={() => navigate(`/proposals/${item.id}/show`)}>
              <Box sx={{ minWidth: 0 }}><Typography sx={{ fontWeight: 700 }} noWrap>{item.current_version?.title || 'Без названия'}</Typography><Typography variant="caption" color="text.secondary">{item.speaker_id} · версия {item.version}</Typography></Box>
              <StatusTag status={item.status} />
            </Box>)}
          </Stack>}
        </CardContent></Card>
      </Grid>
      <Grid size={{ xs: 12, md: 5 }}>
        <Card className="surface-card"><CardContent>
          <Typography variant="h6" sx={{ fontWeight: 800, mb: .5 }}>Текущий раунд</Typography>
          {rounds.isLoading ? <Skeleton height={90} /> : rounds.error ? null : latestRound ? <Stack spacing={1.5}>
            <Typography variant="h5" sx={{ fontWeight: 800 }}>{latestRound.edition_id}</Typography>
            <Stack direction="row" spacing={1}><StatusTag status={latestRound.status} /><Chip size="small" label={`${latestRound.min_reviews} рецензии минимум`} /></Stack>
            <Typography color="text.secondary">Приём до {new Date(latestRound.deadline).toLocaleString('ru-RU')}</Typography>
            <Button variant="outlined" onClick={() => navigate(`/rounds/${latestRound.id}/show`)}>Открыть раунд</Button>
          </Stack> : <EmptyState text="Раунд ещё не создан." action={<Button onClick={() => navigate('/rounds/create')}>Создать раунд</Button>} />}
        </CardContent></Card>
        <Card className="surface-card" sx={{ mt: 2 }}><CardContent>
          <Typography variant="h6" sx={{ fontWeight: 800, mb: 1 }}>Быстрый переход</Typography>
          <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}><Button onClick={() => navigate('/rounds')}>Раунды отбора</Button><Button onClick={() => navigate('/proposals')}>Заявки</Button><Button onClick={() => navigate('/rounds/create')}>Новый раунд</Button></Stack>
        </CardContent></Card>
      </Grid>
    </Grid>
  </Box>;
}

function StatCard({ label, value, accent, loading }: { label: string; value: string | number; accent: string; loading: boolean }) {
  return <Card className={`stat-card stat-${accent}`}><CardContent><Typography color="text.secondary" variant="body2">{label}</Typography>{loading ? <Skeleton width={70} height={48} /> : <Typography variant="h3" sx={{ fontWeight: 800 }}>{value}</Typography>}</CardContent></Card>;
}

function StatusTag({ status }: { status: string }) {
  const labels: Record<string,string> = { draft:'Черновик',submitted:'Подана',in_review:'На рецензии',accepted:'Принята',confirmed:'Подтверждена',rejected:'Отклонена',revision_requested:'Доработка',revision_pending:'На согласовании',withdrawn:'Отозвана',declined:'Отказ',declined_after_confirmation:'Отказ',not_confirmed:'Срок истёк',open:'Открыт',closed:'Закрыт' };
  return <span className={`status-pill status-${status}`}>{labels[status] || status}</span>;
}

function EmptyState({ text, action }: { text: string; action?: React.ReactNode }) {
  return <Box className="empty-state"><Typography color="text.secondary">{text}</Typography>{action}</Box>;
}
