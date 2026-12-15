import { type Edition } from './api';

export type Member = { id: string; email: string; display_name: string };
export type Group = {
  id: string;
  group_name: string;
  edition_id: string;
  members: Member[];
  permissions: string[];
};
export type Permission = { name: string; description: string };
export type Access = { user_id: string; email: string; display_name: string; edition_id: string };
export const endpoint = '/auth/admin/groups';
export const templates: Record<string, string[]> = {
  Спикеры: [
    'proposal.submit',
    'proposal.edit',
    'proposal.withdraw',
    'discussion.speaker',
    'participation.confirm',
    'participation.decline',
  ],
  Рецензенты: ['review.assignment.view', 'review.submit', 'discussion.internal'],
  Организаторы: [
    'round.manage',
    'proposal.manage',
    'review.assignment.manage',
    'decision.manage',
    'discussion.internal',
    'notification.retry',
    'participation.expire',
  ],
};
export function editionLabel(code: string, catalog: Edition[]) {
  return code === '*' ? 'Все конференции' : catalog.find((r) => r.edition_id === code)?.title || code;
}
export function groupLabel(group: Group) {
  if (group.group_name === 'platform-admin') return 'Администраторы платформы';
  const preset = Object.entries(templates).find(
    ([, rights]) =>
      rights.length === group.permissions.length && rights.every((p) => group.permissions.includes(p)),
  );
  return preset ? preset[0] + ' · ' + group.group_name : group.group_name;
}

export type Settings = { catalog: Edition[]; permissions: Permission[]; reload: () => void };
