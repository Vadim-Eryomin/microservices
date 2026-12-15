import { CalendarClock, Check, Pencil, Send } from 'lucide-react';
import { can, dateTime, useUser } from './api';
import { ConfirmAction, fields, isOpen, missingFields, type ActionProps } from './proposal-model';

export function SpeakerActions({ proposal, busy, run, onEdit }: ActionProps & { onEdit: () => void }) {
  const user = useUser();
  const { status, round, confirmation_deadline: deadline, changes_locked: locked } = proposal;
  const path = `/api/proposals/${proposal.id}`;
  const allowed = (permission: string) => can(user, permission, round.edition_id);
  const open = isOpen(round);
  const draft = status === 'draft';
  const review = ['submitted', 'in_review', 'revision_requested'].includes(status);
  const edit = !locked && ((draft && open) || review) && allowed('proposal.edit');
  const withdraw =
    !locked && (draft || review || status === 'revision_pending') && allowed('proposal.withdraw');
  const missing = missingFields(proposal.current_version);
  const ready =
    draft &&
    open &&
    !missing.length &&
    proposal.current_version.authors.includes(user.id) &&
    allowed('proposal.submit');
  const expired = status === 'accepted' && deadline && Date.parse(deadline) <= Date.now();
  const accepted = status === 'accepted' && !expired;
  const confirmed = status === 'confirmed';

  const hints: Record<string, string> = {
    draft: !open
      ? 'Приём заявок закрыт.'
      : missing.length
        ? 'Заполните недостающие поля и подайте заявку до конца приёма.'
        : 'Заявка готова к подаче. Проверьте текст и отправьте его комитету.',
    submitted: 'Комитет получил заявку. Следующий шаг — назначение рецензентов.',
    in_review: 'Рецензенты оценивают доклад. Вопросы и ответы появятся в обсуждении.',
    revision_requested:
      'Комитет попросил доработать заявку. Учтите комментарий и отправьте правки на согласование.',
    revision_pending: 'Комитет рассматривает правки. Согласованная версия сохранена в истории.',
    accepted: expired
      ? 'Срок подтверждения истёк.'
      : 'Доклад принят. Подтвердите участие, чтобы он вошёл в программу.',
    acceptance_replaced:
      'Комитет выбрал другой ваш доклад для этого выпуска. Это решение сохранено в истории.',
    confirmed: 'Участие подтверждено. Если планы изменятся, сообщите об отказе.',
    not_confirmed: 'Срок подтверждения прошёл. Место в программе освобождено.',
    rejected: 'Доклад не вошёл в программу этого выпуска.',
    declined: 'Вы отказались от участия.',
    declined_after_confirmation:
      'Ваш отказ зарегистрирован. Место в программе будет доступно другим спикерам.',
    withdrawn: 'Заявка отозвана. Комитет больше её не рассматривает.',
  };
  return (
    <section className="panel proposal-section">
      <h2>{accepted || confirmed ? 'Участие в программе' : 'Статус заявки'}</h2>
      {proposal.acceptance_conflict ? (
        <p className="proposal-warning">
          Для этого выпуска принято несколько ваших докладов. Программный комитет уточняет, какой из них
          оставить. Подтверждение временно недоступно.
        </p>
      ) : (
        <p>{locked ? 'Изменения временно недоступны. Результат появится в кабинете.' : hints[status]}</p>
      )}
      {draft && open && missing.length > 0 && (
        <p className="proposal-caption">
          Осталось заполнить {missing.map((key) => fields[key].toLowerCase()).join(', ')}.
        </p>
      )}
      {draft && open && !edit && !ready && (
        <p className="proposal-warning">Попросите организаторов дать вам право на редактирование заявки.</p>
      )}
      {accepted && deadline && !proposal.acceptance_conflict && (
        <p className="proposal-line">
          <CalendarClock size={17} />
          Подтвердите до {dateTime(deadline)}
        </p>
      )}
      {!locked && open && (draft || review) && (
        <p className="proposal-line">
          <CalendarClock size={17} />
          Приём до {dateTime(round.deadline)}
        </p>
      )}
      {ready && (
        <button
          className="btn primary"
          disabled={busy}
          onClick={() =>
            run({
              path: `${path}/submit`,
              body: { version: proposal.version },
              success: 'Заявка подана.',
            })
          }
        >
          <Send size={17} />
          Подать заявку
        </button>
      )}
      {edit && (
        <button className={ready ? 'btn' : 'btn primary'} disabled={busy} onClick={onEdit}>
          <Pencil size={17} />
          {!open ? 'Предложить правки' : 'Редактировать'}
        </button>
      )}
      {withdraw && (
        <ConfirmAction
          label="Отозвать заявку"
          confirm="Отозвать"
          busy={busy}
          detail="Отозвать заявку? Возобновить её рассмотрение будет нельзя."
          onConfirm={() => run({ path: `${path}/withdraw`, success: 'Заявка отозвана.' })}
        />
      )}
      {accepted && !proposal.acceptance_conflict && allowed('participation.confirm') && (
        <button
          className="btn primary"
          disabled={busy}
          onClick={() =>
            run({
              path: `${path}/confirm`,
              success: 'Участие подтверждено.',
            })
          }
        >
          <Check size={18} />
          Подтвердить участие
        </button>
      )}
      {(accepted || confirmed) && allowed('participation.decline') && (
        <ConfirmAction
          label="Отказаться от участия"
          confirm="Подтвердить отказ"
          busy={busy}
          detail={
            confirmed
              ? 'Место в программе будет освобождено. Организаторы получат уведомление об отказе.'
              : 'Ваш доклад не войдёт в программу. Подтвердить участие позднее не получится.'
          }
          onConfirm={() => run({ path: `${path}/decline`, success: 'Отказ от участия зарегистрирован.' })}
        />
      )}
    </section>
  );
}
