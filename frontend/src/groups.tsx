import { useState } from 'react';
import { ArrowLeft, ChevronRight, Plus, ShieldCheck, Users } from 'lucide-react';
import { Link, useLocation } from 'react-router-dom';
import { api, useAction, useLoad, type Edition } from './api';
import { Failure, Loading } from './ui';
import { type Access, type Group, type Permission, editionLabel, endpoint, groupLabel } from './group-model';
import { GroupCard, GroupForm } from './group-settings';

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
