import { CalendarClock, Check, ChevronRight, CircleCheck, Info, Save, Send } from 'lucide-react';
import { can, dateTime } from './api';
import { fields, requiredFields } from './proposal-model';
import { type Editor } from './use-proposal-editor';

export function ProposalProgress({ editor }: { editor: Editor }) {
  const {
    missing,
    late,
    draft,
    round,
    user,
    staleId,
    error,
    disabled,
    proposal,
    changed,
    busy,
    leave,
    validating,
  } = editor;
  return (
    <aside id="proposal-save" className="stack proposal-side">
      <section className="panel proposal-section">
        <div className="proposal-between">
          <h2>
            {missing.length ? (
              'Готовность'
            ) : (
              <>
                <CircleCheck size={19} />
                Всё заполнено
              </>
            )}
          </h2>
          <strong>
            {requiredFields.length - missing.length} из {requiredFields.length}
          </strong>
        </div>
        <progress
          className="proposal-progress"
          value={requiredFields.length - missing.length}
          max={requiredFields.length}
          aria-label="Заполнено обязательных полей"
        />
        <p className="proposal-line">
          {late ? <Info size={18} /> : <CalendarClock size={18} />}
          {late
            ? draft
              ? 'Приём заявок закрыт'
              : 'Комитет рассмотрит новую версию. Пока идут обсуждения, предыдущая версия останется согласованной.'
            : `Приём до ${dateTime(round.deadline)}`}
        </p>
        {!late &&
          (!can(user, 'proposal.edit', round.edition_id) ? (
            <p className="proposal-warning">
              Для изменения черновика после сохранения попросите у организаторов право на редактирование.
            </p>
          ) : (
            <p className="proposal-caption">
              {draft
                ? 'Черновик можно сохранить в любой момент. Для подачи заполните все восемь полей.'
                : 'Обновлённая версия сразу заменит текущую. Рецензенты оценят её заново.'}
            </p>
          ))}
        {staleId && (
          <p className="proposal-warning">
            Сохранение приостановлено. Сравнение с актуальной заявкой находится в начале страницы.
          </p>
        )}
        {!staleId && error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {draft && !late && (
          <button className="btn primary" type="submit" value="submit" disabled={disabled}>
            <Send size={17} />
            Подать заявку
          </button>
        )}
        {(!draft || !late) && (
          <button
            className={draft ? 'btn' : 'btn primary'}
            type="submit"
            value="save"
            disabled={disabled || (!!proposal && !changed)}
          >
            {draft ? <Save size={17} /> : <Check size={17} />}
            {busy
              ? 'Сохраняем…'
              : draft
                ? 'Сохранить черновик'
                : late
                  ? 'Отправить на согласование'
                  : 'Сохранить изменения'}
          </button>
        )}
        <button type="button" className="proposal-cancel" onClick={leave} disabled={busy}>
          Отмена
        </button>
        {missing.length > 0 && (
          <div className="proposal-incomplete">
            <p className="proposal-caption">
              {validating ? 'Заполните обязательные поля' : 'Осталось заполнить'}
            </p>
            <div className="proposal-missing">
              {missing.map((key) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => document.getElementById(`proposal-${key}`)?.focus()}
                >
                  {fields[key]}
                  <ChevronRight size={14} />
                </button>
              ))}
            </div>
          </div>
        )}
      </section>
      {round.criteria.length > 0 && (
        <section className="panel proposal-section">
          <h3>Критерии оценки</h3>
          <ul className="proposal-criteria">
            {round.criteria.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      )}
    </aside>
  );
}
