import type { DataProvider } from 'react-admin';

async function request(base: string, path: string, method = 'GET', body?: unknown, token = true) {
  const accessToken = token ? localStorage.getItem('cfp-access-token') : null;
  const response = await fetch(`${base}${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw Object.assign(new Error(typeof error.detail === 'string' ? error.detail : `HTTP ${response.status}`), { status: response.status });
  }
  if (response.status === 204) return null;
  return response.json();
}

const API = '/api';
const IDENTITY = '/auth';
export const identityRequest = (path: string, method = 'GET', body?: unknown, token = true) => request(IDENTITY, path, method, body, token);
export const apiRequest = (path: string, method = 'GET', body?: unknown, token = true) => request(API, path, method, body, token);
export const publicRequest = (path: string) => apiRequest(path, 'GET', undefined, false);

export const dataProvider = {
  async getList(resource) {
    const data = resource === 'groups'
      ? await identityRequest('/admin/groups')
      : await apiRequest(`/${resource}`);
    return { data, total: data.length };
  },
  async getOne(resource, { id }) {
    const data = resource === 'groups'
      ? await identityRequest(`/admin/groups/${id}`)
      : await apiRequest(`/${resource}/${id}`);
    return { data };
  },
  async create(resource, { data }) {
    const payload = resource === 'rounds'
      ? {
          edition_id: data.edition_id,
          deadline: new Date(data.deadline).toISOString(),
          criteria: Array.isArray(data.criteria) ? data.criteria : data.criteriaText.split('\n').map((value: string) => value.trim()).filter(Boolean),
          min_reviews: Number(data.min_reviews),
        }
      : data;
    const created = resource === 'groups'
      ? await identityRequest('/admin/groups', 'POST', data)
      : await apiRequest(`/${resource}`, 'POST', payload);
    return { data: created };
  },
  async update(resource, { id, data }) {
    const updated = resource === 'groups'
      ? await identityRequest(`/admin/groups/${id}`, 'PUT', data)
      : await apiRequest(`/${resource}/${id}`, 'PUT', data);
    return { data: updated };
  },
  async delete(resource, { id }) {
    const deleted = resource === 'groups'
      ? await identityRequest(`/admin/groups/${id}`, 'DELETE')
      : await apiRequest(`/${resource}/${id}`, 'DELETE');
    return { data: deleted || { id } };
  },
  async getMany(resource, { ids }) {
    const data = await Promise.all(ids.map(id => resource === 'groups'
      ? identityRequest(`/admin/groups/${id}`) : apiRequest(`/${resource}/${id}`)));
    return { data };
  },
  async getManyReference(resource, params) {
    const result = await this.getList(resource, params);
    return result;
  },
  async updateMany() { throw new Error('Массовое изменение пока недоступно'); },
  async deleteMany() { throw new Error('Массовое удаление пока недоступно'); },
  async command(path: string, method = 'POST', body?: unknown) {
    return apiRequest(path, method, body);
  },
  async identityCommand(path: string, method = 'POST', body?: unknown) { return identityRequest(path, method, body); },
} satisfies DataProvider & { command: (path: string, method?: string, body?: unknown) => Promise<any> };
