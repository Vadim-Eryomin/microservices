import { useState } from 'react';
import { UserPlus, X } from 'lucide-react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { api, useAction, useUser } from './api';
import { type Group, type Settings, editionLabel, endpoint, groupLabel, templates } from './group-model';
import { useUnsavedChanges } from './navigation';

export function GroupForm({ group, catalog, permissions, reload }: Settings & { group?: Group }) {
  const navigate = useNavigate();
  const [dirty, setDirty] = useState(false);
  const guard = useUnsavedChanges(dirty);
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
        onChange={() => setDirty(true)}
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          void run(async () => {
            const saved = await api<Group>(endpoint + (group ? '/' + group.id : ''), group ? 'PUT' : 'POST', {
              group_name: form.get('group_name'),
              edition_id: other ? String(form.get('other')).trim() : code,
              permissions: rights,
            });
            guard.saved();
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
                onClick={() => {
                  setRights(grants);
                  setDirty(true);
                }}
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

export function GroupCard({ group, permissions, catalog, reload }: Settings & { group: Group }) {
  const protectedGroup = group.group_name === 'platform-admin';
  const [email, setEmail] = useState('');
  const membership = useUnsavedChanges(!!email);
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
              membership.saved();
              setEmail('');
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
                    if (
                      !window.confirm(
                        'Убрать из группы участника ' +
                          member.display_name +
                          '?' +
                          (email ? ' Введённый адрес почты не сохранится.' : ''),
                      )
                    )
                      return;
                    await api(path + '/members/' + member.id, 'DELETE');
                    membership.saved();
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
                membership.saved();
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
