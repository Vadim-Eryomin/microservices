import { Create, Datagrid, DateField, DateTimeInput, List, NumberField, Show, SimpleForm, SimpleShowLayout, TextField, TextInput, required, useDataProvider, useNotify, useRecordContext, useRefresh } from 'react-admin';
import { Button, Chip, Stack, Typography } from '@mui/material';
import { useState } from 'react';
import { dataProvider } from './provider';

function CriteriaField({ label: _label }: { label?: string }) {
  const record = useRecordContext<{ criteria?: string[] }>();
  return <Stack direction="row" spacing={0.5}>{(record?.criteria || []).map(item => <Chip key={item} label={item} size="small" variant="outlined" />)}</Stack>;
}

export function RoundList() {
  return <List perPage={20} sort={{ field: 'created_at', order: 'DESC' }}>
    <Datagrid rowClick="show" bulkActionButtons={false}>
      <TextField source="edition_id" label="Выпуск" />
      <DateField source="deadline" showTime label="Дедлайн" />
      <CriteriaField label="Критерии" />
      <NumberField source="min_reviews" label="Мин. рецензий" />
      <TextField source="status" label="Статус" />
    </Datagrid>
  </List>;
}

export function RoundCreate() {
  return <Create title="Новый раунд отбора" redirect="list" transform={data => ({
    edition_id: data.edition_id,
    deadline: new Date(data.deadline).toISOString(),
    criteria: data.criteriaText.split('\n').map((item: string) => item.trim()).filter(Boolean),
    min_reviews: Number(data.min_reviews),
  })}>
    <SimpleForm>
      <TextInput source="edition_id" label="ID выпуска конференции" validate={required()} fullWidth />
      <DateTimeInput source="deadline" label="Окончание приёма" validate={required()} fullWidth />
      <TextInput source="criteriaText" label="Критерии оценки · по одному на строку" multiline minRows={3} validate={required()} fullWidth />
      <TextInput source="min_reviews" label="Минимум завершённых рецензий" type="number" defaultValue={2} validate={required()} />
    </SimpleForm>
  </Create>;
}

export function RoundShow() {
  return <Show>
    <SimpleShowLayout>
      <Typography variant="overline" color="primary">РАУНД ОТБОРА</Typography>
      <TextField source="edition_id" label="Выпуск" />
      <TextField source="status" label="Статус" />
      <DateField source="deadline" showTime label="Дедлайн" />
      <NumberField source="min_reviews" label="Минимум рецензий" />
      <CriteriaField label="Критерии оценки" />
      <CloseRoundAction />
    </SimpleShowLayout>
  </Show>;
}

function CloseRoundAction() {
  const record = useRecordContext<any>();
  const provider = useDataProvider() as typeof dataProvider;
  const notify = useNotify();
  const refresh = useRefresh();
  const [busy, setBusy] = useState(false);
  if (!record || record.status !== 'open') return null;
  return <Button disabled={busy} color="warning" variant="contained" onClick={async () => {
    setBusy(true);
    try { await provider.command(`/rounds/${record.id}/close`); notify('Приём заявок закрыт', { type: 'success' }); refresh(); }
    catch (error) { notify(error instanceof Error ? error.message : 'Не удалось закрыть раунд', { type: 'error' }); }
    finally { setBusy(false); }
  }}>Закрыть приём</Button>;
}
