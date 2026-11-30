import { identityRequest } from './provider';

type Credentials = { email: string; password: string };

export const authProvider = {
  login: async ({ email, password }: Credentials) => {
    const result = await identityRequest('/login', 'POST', { email, password }, false);
    localStorage.setItem('cfp-access-token', result.access_token);
  },
  logout: async () => {
    localStorage.removeItem('cfp-access-token');
  },
  checkAuth: async () => {
    if (!localStorage.getItem('cfp-access-token')) throw { message: false };
  },
  checkError: async (error: { status?: number }) => {
    if (error.status === 401) {
      localStorage.removeItem('cfp-access-token');
      throw { message: false };
    }
  },
  getIdentity: async () => {
    const user = await identityRequest('/me');
    return { id: user.id, fullName: user.display_name, email: user.email };
  },
  getPermissions: async () => {
    const user = await identityRequest('/me');
    return user.permissions;
  },
};
