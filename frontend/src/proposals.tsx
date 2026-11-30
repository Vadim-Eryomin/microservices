import { Datagrid, DateField, FunctionField, List, Show, TextField, useDataProvider, useNotify, useRecordContext, useRefresh } from 'react-admin';
import { Alert, Box, Button, Card, CardContent, Divider, FormControl, InputLabel, MenuItem, Select, Stack, TextField as MuiTextField, Typography } from '@mui/material';
import { useState } from 'react';
import { dataProvider } from './provider';

const statusLabel: Record<string, string> = {
  draft: 'Черновик', submitted: 'Подана', in_review: 'На рецензии', withdrawn: 'Отозвана',
  accepted: 'Принята', rejected: 'Отклонена', revision_requested: 'Нужна доработка',
  revision_pending: 'Доработка на согласовании', confirmed: 'Подтверждена',
  declined: 'Отказ до подтверждения', declined_after_confirmation: 'Отказ после подтверждения',
  not_confirmed: 'Срок подтверждения истёк',
};

function StatusField({ label: _label }: { label?: string }) {
  const record = useRecordContext<{ status?: string }>();
  const value = record?.status || '';
  return <span className={`status-pill status-${value}`}>{statusLabel[value] || value}</span>;
}

export function ProposalList() {
  return <List perPage={25} sort={{ field: 'created_at', order: 'DESC' }}>
    <Datagrid rowClick="show" bulkActionButtons={false}>
      <TextField source="id" label="ID заявки" />
      <FunctionField label="Доклад" render={(record: any) => record.current_version?.title || '—'} />
      <TextField source="speaker_id" label="Спикер" />
      <StatusField label="Статус" />
      <FunctionField label="Версия" render={(record: any) => `v${record.version}`} />
      <DateField source="updated_at" showTime label="Обновлена" />
    </Datagrid>
  </List>;
}

function ProposalCommands() {
  const record = useRecordContext<any>();
  const provider = useDataProvider() as typeof dataProvider;
  const notify = useNotify();
  const refresh = useRefresh();
  const [reviewer, setReviewer] = useState('');
  const [outcome, setOutcome] = useState('accepted');
  const [feedback, setFeedback] = useState('');
  const [busy, setBusy] = useState(false);
  if (!record) return null;

  async function run(path: string, body?: unknown, method = 'POST') {
    setBusy(true);
    try {
      await provider.command(path, method, body);
      notify('Изменение сохранено', { type: 'success' });
      refresh();
    } catch (error) {
      notify(error instanceof Error ? error.message : 'Не удалось выполнить действие', { type: 'error' });
    } finally { setBusy(false); }
  }

  return <Stack spacing={2} className="command-panel">
    {['submitted', 'in_review'].includes(record.status) && <Card variant="outlined"><CardContent>
      <Typography variant="h6" sx={{ mb: 1 }}>Назначить рецензента</Typography>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
        <MuiTextField size="small" label="ID рецензента" value={reviewer} onChange={event => setReviewer(event.target.value)} />
        <Button variant="contained" disabled={!reviewer || busy} onClick={() => run(`/proposals/${record.id}/assignments`, { reviewer_id: reviewer })}>Назначить</Button>
        <Button disabled={!reviewer || busy} onClick={() => run(`/proposals/${record.id}/assignments/${encodeURIComponent(reviewer)}`, undefined, 'DELETE')}>Снять назначение</Button>
      </Stack>
    </CardContent></Card>}
    {record.status === 'revision_pending' && <Card variant="outlined"><CardContent>
      <Typography variant="h6" sx={{ mb: 1 }}>Согласование новой версии</Typography>
      <Stack direction="row" spacing={1}>
        <Button variant="contained" disabled={busy} onClick={() => run(`/proposals/${record.id}/revision-approval`, { approved: true })}>Одобрить и отправить на рецензирование</Button>
        <Button color="error" disabled={busy} onClick={() => run(`/proposals/${record.id}/revision-approval`, { approved: false })}>Отклонить правку</Button>
      </Stack>
    </CardContent></Card>}
    {['submitted', 'in_review'].includes(record.status) && <Card variant="outlined"><CardContent>
      <Typography variant="h6" sx={{ mb: 1 }}>Решение программного комитета</Typography>
      <Stack spacing={1.5}>
        <FormControl size="small"><InputLabel>Решение</InputLabel><Select label="Решение" value={outcome} onChange={event => setOutcome(event.target.value)}>
          <MenuItem value="accepted">Принять</MenuItem><MenuItem value="rejected">Отклонить</MenuItem><MenuItem value="revision_requested">Запросить доработку</MenuItem>
        </Select></FormControl>
        <MuiTextField label="Обратная связь спикеру" multiline minRows={2} value={feedback} onChange={event => setFeedback(event.target.value)} />
        <Box><Button variant="contained" color="secondary" disabled={busy} onClick={() => run(`/proposals/${record.id}/decisions`, { outcome, speaker_feedback: feedback })}>Зафиксировать решение</Button></Box>
      </Stack>
    </CardContent></Card>}
  </Stack>;
}

function RetryMailButton({ id }: { id: string }) {
  const provider = useDataProvider() as typeof dataProvider;
  const notify = useNotify();
  const refresh = useRefresh();
  const [busy, setBusy] = useState(false);
  return <Button size="small" disabled={busy} onClick={async () => {
    setBusy(true);
    try { await provider.command(`/notifications/${id}/retry`); notify('Отправка письма выполнена', { type: 'success' }); refresh(); }
    catch (error) { notify(error instanceof Error ? error.message : 'Не удалось отправить письмо', { type: 'error' }); }
    finally { setBusy(false); }
  }}>Повторить письмо</Button>;
}

function ProposalContent() {
  const record = useRecordContext<any>();
  if (!record) return null;
  const current = record.current_version || {};
  const prior = record.versions?.find((version: any) => version.version === current.version - 1);
  return <Stack spacing={2}>
    <Alert severity="info">Версия {current.version}. Текст для ПК хранится отдельно от публичного описания.</Alert>
    {record.status === 'revision_pending' && prior && <Card variant="outlined"><CardContent>
      <Typography variant="h6" sx={{ fontWeight: 800, mb: 1 }}>Сравнение версий перед согласованием</Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>Слева — версия, которую рецензировали; справа — предложенная правка.</Typography>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' }, gap: 2 }}>
        {[{ label: `До · v${prior.version}`, version: prior }, { label: `Предложение · v${current.version}`, version: current }].map(({ label, version }) => <Box key={label} sx={{ p: 2, border: '1px solid #e8ecf3', borderRadius: 2, bgcolor: '#fafbfe' }}>
          <Typography variant="overline" color="primary">{label}</Typography>
          <Typography variant="subtitle1" sx={{ fontWeight: 800, mt: 1 }}>{version.title}</Typography>
          <Typography variant="subtitle2" sx={{ mt: 1 }}>Аннотация</Typography><Typography variant="body2">{version.abstract}</Typography>
          <Typography variant="subtitle2" sx={{ mt: 1 }}>Публичное описание</Typography><Typography variant="body2">{version.public_description}</Typography>
          <Typography variant="subtitle2" sx={{ mt: 1 }}>Материалы для ПК</Typography><Typography variant="body2">{version.committee_notes || 'Не указаны'}</Typography>
          <Typography variant="subtitle2" sx={{ mt: 1 }}>Авторы</Typography><Typography variant="body2">{(version.authors || []).join(', ')}</Typography>
        </Box>)}
      </Box>
    </CardContent></Card>}
    <Card variant="outlined"><CardContent>
      <Typography variant="overline" color="primary">ЗАЯВКА</Typography>
      <Typography variant="h5" sx={{ fontWeight: 800, mb: 1 }}>{current.title}</Typography>
      <Typography color="text.secondary" sx={{ mb: 1 }}>Спикер: {record.speaker_id} · Статус: {statusLabel[record.status] || record.status}</Typography>
      <Divider sx={{ my: 2 }} />
      <Typography variant="subtitle2">Аннотация</Typography><Typography sx={{ mb: 2 }}>{current.abstract}</Typography>
      <Typography variant="subtitle2">Публичное описание</Typography><Typography sx={{ mb: 2 }}>{current.public_description}</Typography>
      <Typography variant="subtitle2">Материалы для ПК</Typography><Typography>{current.committee_notes || 'Не указаны'}</Typography>
      <Typography variant="subtitle2" sx={{ mt: 2 }}>Авторы</Typography><Typography>{(current.authors || []).join(', ')}</Typography>
    </CardContent></Card>
    <Card variant="outlined"><CardContent>
      <Typography variant="h6" sx={{ mb: 1 }}>Рецензии</Typography>
      {record.reviews?.length ? record.reviews.map((review: any, index: number) => <Box key={`${review.reviewer_id}-${review.version}-${index}`} sx={{ mb: 2 }}>
        <Typography sx={{ fontWeight: 700 }}>{review.reviewer_id} · версия {review.version}</Typography>
        <Typography variant="body2">{JSON.stringify(review.scores)}</Typography><Typography>{review.justification}</Typography>
      </Box>) : <Typography color="text.secondary">Рецензий пока нет.</Typography>}
    </CardContent></Card>
    <Card variant="outlined"><CardContent>
      <Typography variant="h6" sx={{ mb: 1 }}>Обсуждение</Typography>
      {record.messages?.length ? record.messages.map((message: any, index: number) => <Box key={index} sx={{ mb: 1 }}><Typography variant="caption">Версия {message.version} · {message.visibility}</Typography><Typography>{message.body}</Typography></Box>) : <Typography color="text.secondary">Сообщений пока нет.</Typography>}
    </CardContent></Card>
    <Card variant="outlined"><CardContent>
      <Typography variant="h6" sx={{ mb: 1 }}>Решения</Typography>
      {record.decisions?.length ? record.decisions.map((decision: any, index: number) => <Stack key={index} direction="row" sx={{ alignItems: 'center', justifyContent: 'space-between', mb: 1 }}>
        <Typography>{statusLabel[decision.outcome] || decision.outcome} · {decision.speaker_feedback || 'Без обратной связи'}</Typography>
        <RetryMailButton id={decision.id} />
      </Stack>) : <Typography color="text.secondary">Решений пока нет.</Typography>}
    </CardContent></Card>
    <ProposalCommands />
  </Stack>;
}

export function ProposalShow() {
  return <Show><ProposalContent /></Show>;
}
