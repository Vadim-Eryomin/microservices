import { useState } from 'react';
import { ArrowLeft, ChevronRight, Plus, ShieldCheck, UserPlus, Users, X } from 'lucide-react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { api, useAction, useLoad, useUser, type Edition } from './api';
import { Failure, Loading } from './ui';

type Member = { id: string; email: string; display_name: string };
type Group = { id: string; group_name: string; edition_id: string; members: Member[]; permissions: string[] };
type Permission = { name: string; description: string };
type Access = { user_id: string; email: string; display_name: string; edition_id: string };
const endpoint = '/auth/admin/groups';
const templates: Record<string, string[]> = {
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
function editionLabel(code: string, catalog: Edition[]) {
  return code === '*' ? 'Все конференции' : catalog.find((r) => r.edition_id === code)?.title || code;
}
function groupLabel(group: Group) {
  if (group.group_name === 'platform-admin') return 'Администраторы платформы';
  const preset = Object.entries(templates).find(
    ([, rights]) =>
      rights.length === group.permissions.length && rights.every((p) => group.permissions.includes(p)),
  );
  return preset ? preset[0] + ' · ' + group.group_name : group.group_name;
}

export default function Groups() {
  const { pathname } = useLocation();
  const [, , id, mode] = pathname.split('/');
  const groups = useLoad<Group[]>(endpoint);
  const permissions = useLoad<Permission[]>('/auth/admin/permission-catalog');
  const catalog = useLoad<Edition[]>('/api/catalog');
  const requests = useLoad<Access[]>('/auth/admin/access-requests');
  const error = [groups, permissions, catalog, requests].find((x) => x.error);
  if (error) return <Failure error={error.error} retry={error.retry} />;
  if (!groups.data || !permissions.data || !catalog.data || !requests.data) return <Loading />;
  const record = groups.data.find((g) => g.id === id);
  const reload = () => {
    groups.retry();
    requests.retry();
  };
  const data = { catalog: catalog.data, permissions: permissions.data, reload };
  if (id)
    return (
      <section className="narrow stack">
        <Link className="back" to="/groups">
          <ArrowLeft size={17} />
          Группы и доступ
        </Link>
        {id === 'create' || (record && mode === 'edit' && record.group_name !== 'platform-admin') ? (
          <GroupForm key={id} group={record} {...data} />
        ) : record ? (
          <GroupCard group={record} {...data} />
        ) : (
          <p className="error">Группа не найдена.</p>
        )}
      </section>
    );
  return (
    <section className="stack">
      <div className="section-title">
        <h1>Группы и доступ</h1>
        <Link to="/groups/create" className="btn primary">
          <Plus />
          Создать группу
        </Link>
      </div>
      {!!requests.data.length && (
        <div className="panel stack">
          <h2>
            Запросы спикеров <span className="count">{requests.data.length}</span>
          </h2>
          {requests.data.map((item) => (
            <AccessRow
              key={item.user_id + item.edition_id}
              item={item}
              groups={groups.data!}
              catalog={catalog.data!}
              reload={reload}
            />
          ))}
        </div>
      )}
      {groups.data.length === 1 && (
        <div className="notice">
          Начните с группы организаторов. Выберите конференцию и добавьте в группу тех, кто откроет приём
          докладов. Спикерам и рецензентам нужны отдельные группы.
        </div>
      )}
      <div className="panel listing">
        {groups.data.map((group) => (
          <Link className="list-item" key={group.id} to={'/groups/' + group.id + '/show'}>
            <span className="blank-icon">
              {group.group_name === 'platform-admin' ? <ShieldCheck /> : <Users />}
            </span>
            <div className="grow">
              <h3>{groupLabel(group)}</h3>
              <span className="muted">{editionLabel(group.edition_id, catalog.data!)}</span>
            </div>
            <span className="muted">Участников — {group.members.length}</span>
            <ChevronRight size={20} />
          </Link>
        ))}
      </div>
    </section>
  );
}

type Settings = { catalog: Edition[]; permissions: Permission[]; reload: () => void };
function AccessRow({
  item,
  groups,
  catalog,
  reload,
}: {
  item: Access;
  groups: Group[];
  catalog: Edition[];
  reload: () => void;
}) {
  const possible = groups.filter(
    (g) => g.edition_id === item.edition_id && g.permissions.includes('proposal.submit'),
  );
  const [id, select] = useState(possible.length === 1 ? possible[0].id : '');
  const { run, error, busy } = useAction();
  return (
    <div className="stack divided">
      <div>
        <h3>{item.display_name}</h3>
        <p className="muted">
          {item.email} · {editionLabel(item.edition_id, catalog)}
        </p>
      </div>
      {possible.length > 0 && (
        <label>
          Группа спикеров
          <select value={id} onChange={(e) => select(e.target.value)}>
            <option value="">Выберите группу</option>
            {possible.map((g) => (
              <option key={g.id} value={g.id}>
                {g.group_name}
              </option>
            ))}
          </select>
        </label>
      )}
      {id && (
        <small>
          Будут выданы все права выбранной группы. Проверьте её состав разрешений перед добавлением.
        </small>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="actions">
        {possible.length ? (
          <button
            className="btn primary"
            disabled={!id || busy}
            onClick={() =>
              run(async () => {
                await api(endpoint + '/' + id + '/members', 'POST', { email: item.email });
                reload();
              })
            }
          >
            Добавить в группу
          </button>
        ) : (
          <Link to={'/groups/create?edition=' + encodeURIComponent(item.edition_id)} className="btn">
            Создать группу спикеров
          </Link>
        )}
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            run(async () => {
              if (window.confirm('Отклонить запрос от ' + item.display_name + '?')) {
                await api(
                  '/auth/admin/access-requests/' +
                    item.user_id +
                    '?edition_id=' +
                    encodeURIComponent(item.edition_id),
                  'DELETE',
                );
                reload();
              }
            })
          }
        >
          Отклонить
        </button>
      </div>
    </div>
  );
}

function GroupForm({ group, catalog, permissions, reload }: Settings & { group?: Group }) {
  const navigate = useNavigate();
  const edition = new URLSearchParams(useLocation().search).get('edition') || '';
  const [code, setCode] = useState(group?.edition_id || edition);
  const [rights, setRights] = useState(group?.permissions || (edition ? templates['Спикеры'] : []));
  const { run, error, busy } = useAction();
  const other = !!code && code !== '*' && !catalog.some((r) => r.edition_id === code);
  return (
    <>
      <h1>{group ? 'Настройки группы' : 'Новая группа'}</h1>
      <form
        className="panel stack"
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          void run(async () => {
            const saved = await api<Group>(endpoint + (group ? '/' + group.id : ''), group ? 'PUT' : 'POST', {
              group_name: form.get('group_name'),
              edition_id: other ? String(form.get('other')).trim() : code,
              permissions: rights,
            });
            reload();
            navigate('/groups/' + saved.id + '/show');
          });
        }}
      >
        <label>
          Конференция
          <select
            required
            value={other ? 'other' : code}
            onChange={(event) => {
              setCode(event.target.value);
              if (event.target.value !== '*')
                setRights(rights.filter((p) => !['identity.groups.manage', 'outbox.manage'].includes(p)));
            }}
          >
            <option value="">Выберите выпуск</option>
            {catalog.map((entry) => (
              <option key={entry.edition_id} value={entry.edition_id}>
                {entry.title}
              </option>
            ))}
            <option value="other">Другой выпуск по коду</option>
            <option value="*">Все конференции</option>
          </select>
        </label>
        {other && (
          <label>
            Код выпуска
            <input
              name="other"
              maxLength={120}
              required
              pattern="[^*]+"
              defaultValue={code === 'other' ? '' : code}
            />
          </label>
        )}
        {code === '*' && <p className="notice">Эти права действуют для всех выпусков, включая будущие.</p>}
        <label>
          Код группы
          <input
            required
            name="group_name"
            maxLength={120}
            minLength={3}
            pattern="[a-zA-Z0-9][a-zA-Z0-9._\-]*"
            placeholder="Например, conf-2027-org"
            defaultValue={group?.group_name}
          />
          <small>От 3 символов. Латинские буквы, цифры, дефис, точка или подчёркивание.</small>
        </label>
        <div className="stack">
          <h3>Выберите роль или настройте права вручную</h3>
          <div className="actions">
            {Object.entries(templates).map(([name, grants]) => (
              <button
                type="button"
                className={
                  'btn small ' +
                  (rights.length === grants.length && grants.every((p) => rights.includes(p)) ? 'chosen' : '')
                }
                key={name}
                onClick={() => setRights(grants)}
              >
                {name}
              </button>
            ))}
          </div>
          <details open={!!group}>
            <summary>Права группы · {rights.length}</summary>
            {permissions
              .filter((p) => code === '*' || !['outbox.manage', 'identity.groups.manage'].includes(p.name))
              .map((p) => (
                <label className="checkbox" key={p.name}>
                  <input
                    type="checkbox"
                    checked={rights.includes(p.name)}
                    onChange={(event) =>
                      setRights(
                        event.target.checked ? [...rights, p.name] : rights.filter((name) => name !== p.name),
                      )
                    }
                  />
                  {p.description}
                </label>
              ))}
          </details>
        </div>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="btn primary" disabled={!rights.length || busy}>
          {group ? 'Сохранить изменения' : 'Создать группу'}
        </button>
      </form>
    </>
  );
}

function GroupCard({ group, permissions, catalog, reload }: Settings & { group: Group }) {
  const protectedGroup = group.group_name === 'platform-admin';
  const [email, setEmail] = useState('');
  const user = useUser();
  const { busy, run, error } = useAction();
  const navigate = useNavigate();
  const path = endpoint + '/' + group.id;
  return (
    <>
      <div className="section-title">
        <div>
          <h1>{groupLabel(group)}</h1>
          <p className="muted">{editionLabel(group.edition_id, catalog)}</p>
        </div>
        {!protectedGroup && (
          <Link className="btn" to={'/groups/' + group.id + '/edit'}>
            Изменить права
          </Link>
        )}
      </div>
      <div className="panel stack">
        <details>
          <summary>Права группы · {group.permissions.length}</summary>
          <ul>
            {group.permissions.map((name) => (
              <li key={name}>{permissions.find((p) => p.name === name)?.description}</li>
            ))}
          </ul>
        </details>
        <h2>
          Участники <span className="count">{group.members.length}</span>
        </h2>
        {protectedGroup && (
          <p className="notice">Участники этой группы могут управлять всеми правами платформы.</p>
        )}
        <form
          className="stack"
          onSubmit={(event) => {
            event.preventDefault();
            void run(async () => {
              await api(path + '/members', 'POST', { email: email.trim() });
              if (email.trim().toLowerCase() === user.email) window.location.reload();
              else reload();
            });
          }}
        >
          <label>
            Почта зарегистрированного участника
            <input
              type="email"
              placeholder="name@example.com"
              value={email}
              required
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          <div className="actions">
            <button className="btn primary" disabled={busy}>
              <UserPlus />
              Добавить
            </button>
            {!group.members.some((m) => m.id === user.id) && (
              <button className="btn text" type="button" onClick={() => setEmail(user.email)}>
                Вставить мою почту
              </button>
            )}
          </div>
        </form>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {group.members.map((member) => (
          <div key={member.id} className="section-title divided">
            <div>
              <strong>{member.display_name}</strong>
              <p className="muted">{member.email}</p>
            </div>
            {(!protectedGroup || group.members.length > 1) && (
              <button
                className="btn small danger"
                disabled={busy}
                onClick={() =>
                  run(async () => {
                    if (!window.confirm('Убрать из группы участника ' + member.display_name + '?')) return;
                    await api(path + '/members/' + member.id, 'DELETE');
                    if (member.id === user.id) window.location.reload();
                    else reload();
                  })
                }
              >
                <X />
                Убрать
              </button>
            )}
          </div>
        ))}
      </div>
      {!protectedGroup && (
        <div>
          <button
            className="btn danger"
            disabled={busy}
            onClick={() =>
              run(async () => {
                if (!window.confirm('Удалить группу? Её участники потеряют выданные через неё права.'))
                  return;
                await api(path, 'DELETE');
                reload();
                navigate('/groups');
              })
            }
          >
            Удалить группу
          </button>
        </div>
      )}
    </>
  );
}
