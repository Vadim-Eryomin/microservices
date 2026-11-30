import { Create, Datagrid, Edit, EditButton, FunctionField, List, SelectArrayInput, SimpleForm, Show, SimpleShowLayout, TextField, TextInput, TopToolbar, required, useDataProvider, useNotify, useRecordContext, useRefresh } from 'react-admin';
import { Box, Button, Card, CardContent, Chip, Stack, TextField as MuiTextField, Typography } from '@mui/material';
import { useState } from 'react';
import { dataProvider } from './provider';

export const permissionChoices = [
  ['round.manage', 'Раунды: создавать и закрывать приём'],
  ['proposal.submit', 'Спикеры: подавать заявки'],
  ['proposal.edit', 'Спикеры: редактировать заявки'],
  ['proposal.withdraw', 'Спикеры: отзывать заявки'],
  ['proposal.manage', 'ПК: просматривать и управлять заявками'],
  ['review.assignment.manage', 'ПК: назначать и снимать рецензентов'],
  ['review.assignment.view', 'Рецензенты: видеть назначенные заявки'],
  ['review.submit', 'Рецензенты: отмечать конфликт и отправлять рецензии'],
  ['discussion.internal', 'ПК: внутреннее обсуждение'],
  ['discussion.speaker', 'Спикеры: вопросы и ответы'],
  ['decision.manage', 'ПК: принимать решения и согласовывать доработки'],
  ['participation.confirm', 'Спикеры: подтверждать участие'],
  ['participation.decline', 'Спикеры: отказываться от участия'],
  ['participation.expire', 'Организаторы: закрывать истёкшие подтверждения'],
  ['notification.retry', 'ПК: повторять отправку уведомления'],
  ['outbox.manage', 'Операторы: обрабатывать исходящие события'],
  ['identity.groups.manage', 'Администраторы: управлять группами и составом'],
].map(([id, name]) => ({ id, name }));

export function GroupList() {
  return <List perPage={30} sort={{ field: 'edition_id', order: 'ASC' }}>
    <Datagrid rowClick="show" bulkActionButtons={false}>
      <TextField source="group_name" label="Группа" />
      <TextField source="edition_id" label="Выпуск" />
      <FunctionField label="Пользователи" render={(record: any) => record.members?.length ?? 0} />
      <FunctionField label="Прав" render={(record: any) => record.permissions?.length ?? 0} />
      <EditButton label="Изменить права" />
    </Datagrid>
  </List>;
}

export function GroupCreate() {
  return <Create title="Создать группу" redirect="list">
    <SimpleForm>
      <TextInput source="group_name" label="Код группы" helperText="Например: conf-02-12-2026-org" validate={required()} fullWidth />
      <TextInput source="edition_id" label="ID выпуска конференции" helperText="Права группы действуют только в этом выпуске" validate={required()} fullWidth />
      <SelectArrayInput source="permissions" label="Права группы" choices={permissionChoices} optionText="name" optionValue="id" validate={required()} fullWidth />
    </SimpleForm>
  </Create>;
}

export function GroupEdit() {
  return <Edit title="Настроить права группы">
    <SimpleForm>
      <TextInput source="group_name" label="Код группы" validate={required()} fullWidth />
      <TextInput source="edition_id" label="ID выпуска конференции" validate={required()} fullWidth />
      <SelectArrayInput source="permissions" label="Права группы" choices={permissionChoices} optionText="name" optionValue="id" validate={required()} fullWidth />
    </SimpleForm>
  </Edit>;
}

function Memberships() {
  const group = useRecordContext<any>();
  const provider = useDataProvider() as typeof dataProvider;
  const notify = useNotify();
  const refresh = useRefresh();
  const [email, setEmail] = useState('');
  const [busy, setBusy] = useState(false);
  if (!group) return null;
  const identityProvider = provider as typeof dataProvider & { identityCommand: (path: string, method?: string, body?: unknown) => Promise<any> };
  async function change(path: string, method: string, body?: unknown) {
    setBusy(true);
    try { await identityProvider.identityCommand(path, method, body); notify('Состав группы обновлён', { type: 'success' }); setEmail(''); refresh(); }
    catch (error) { notify(error instanceof Error ? error.message : 'Не удалось обновить группу', { type: 'error' }); }
    finally { setBusy(false); }
  }
  return <Card variant="outlined"><CardContent>
    <Typography variant="h6" sx={{ fontWeight: 800, mb: 1 }}>Участники</Typography>
    <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={{ mb: 2 }}>
      <MuiTextField label="Email зарегистрированного пользователя" type="email" value={email} onChange={event => setEmail(event.target.value)} fullWidth />
      <Button variant="contained" disabled={!email || busy} onClick={() => change(`/admin/groups/${group.id}/members`, 'POST', { email })}>Добавить</Button>
    </Stack>
    {group.members?.length ? group.members.map((member: any) => <Stack key={member.id} direction="row" justifyContent="space-between" alignItems="center" sx={{ py: 1, borderTop: '1px solid #edf0f5' }}>
      <Box><Typography fontWeight={700}>{member.display_name}</Typography><Typography variant="body2" color="text.secondary">{member.email}</Typography></Box>
      <Button color="error" disabled={busy} onClick={() => change(`/admin/groups/${group.id}/members/${member.id}`, 'DELETE')}>Убрать</Button>
    </Stack>) : <Typography color="text.secondary">В группе пока никого нет.</Typography>}
  </CardContent></Card>;
}

function PermissionList() {
  const group = useRecordContext<any>();
  if (!group) return null;
  const lookup = new Map(permissionChoices.map(item => [item.id, item.name]));
  return <Stack direction="row" useFlexGap flexWrap="wrap" spacing={1}>
    {(group.permissions || []).map((id: string) => <Chip key={id} label={lookup.get(id) || id} />)}
  </Stack>;
}

export function GroupShow() {
  return <Show actions={<TopToolbar><EditButton label="Изменить группу" /></TopToolbar>}>
    <SimpleShowLayout>
      <TextField source="group_name" label="Группа" />
      <TextField source="edition_id" label="Выпуск" />
      <PermissionList />
      <Memberships />
    </SimpleShowLayout>
  </Show>;
}
