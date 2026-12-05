import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import Layout from "../../components/Layout";
import DateField from "../../components/DateField";
import ConfirmModal from "../../components/ConfirmModal";
import { errorText } from "../../api/tasks";
import {
  createStaffVacation,
  deleteStaffVacation,
  fetchStaffCalendar,
  updateStaffCalendar,
  updateStaffVacation,
  type StaffCalendarRow,
  type StaffVacation,
  type StaffVacationInput,
} from "../../api/staff";

function fullName(e: StaffCalendarRow) {
  return [e.last_name, e.first_name, e.middle_name].filter(Boolean).join(" ") || e.fio || "—";
}

function formatDate(iso: string | null) {
  if (!iso) return "—";
  const [y, m, d] = iso.slice(0, 10).split("-");
  return `${d}.${m}.${y}`;
}

function isBirthdayMonth(iso: string | null) {
  return !!iso && Number(iso.slice(5, 7)) === new Date().getMonth() + 1;
}

function vacationStatus(vacation: StaffVacation) {
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  if (vacation.starts_on <= today && today <= vacation.ends_on) return "now";
  if (vacation.starts_on > today) return "upcoming";
  return "past";
}

/** Отпуска, замы и дни рождения сотрудников — для Директора, Ответственного и Администратора ОО. */
export default function StaffCalendarPage() {
  const navigate = useNavigate();
  const [rows, setRows] = useState<StaffCalendarRow[]>([]);
  const [canEdit, setCanEdit] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [birthdayTarget, setBirthdayTarget] = useState<StaffCalendarRow | null>(null);
  const [vacationTarget, setVacationTarget] = useState<{ employee: StaffCalendarRow; vacation: StaffVacation | null } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<StaffVacation | null>(null);
  const [busy, setBusy] = useState(false);

  const reload = () =>
    fetchStaffCalendar().then((data) => {
      setRows(data.employees);
      setCanEdit(data.can_edit);
    });

  useEffect(() => {
    reload()
      .catch((e) => {
        if ((e as Error).message === "401") navigate("/");
        else setError(errorText(e, "Не удалось загрузить данные"));
      })
      .finally(() => setLoading(false));
  }, [navigate]);

  const visible = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r) =>
      [
        fullName(r),
        r.position,
        r.legacy_vacations,
        r.legacy_deputies,
        ...r.vacations.flatMap((v) => [v.deputy_fio, v.starts_on, v.ends_on]),
      ].filter(Boolean).join(" ").toLowerCase().includes(q),
    );
  }, [rows, search]);

  const removeVacation = async () => {
    if (!deleteTarget) return;
    setBusy(true);
    try {
      await deleteStaffVacation(deleteTarget.id);
      setRows((current) => current.map((employee) => ({
        ...employee,
        vacations: employee.vacations.filter((vacation) => vacation.id !== deleteTarget.id),
      })));
      setDeleteTarget(null);
    } catch (e) {
      setError(errorText(e, "Не удалось удалить отпуск"));
      setDeleteTarget(null);
    } finally {
      setBusy(false);
    }
  };

  const onVacationSaved = (employeeId: number, saved: StaffVacation) => {
    setRows((current) => current.map((employee) => employee.id === employeeId
      ? {
          ...employee,
          vacations: [
            ...employee.vacations.filter((vacation) => vacation.id !== saved.id),
            saved,
          ].sort((a, b) => a.starts_on.localeCompare(b.starts_on)),
        }
      : employee));
    setVacationTarget(null);
  };

  return (
    <Layout>
      <div className="d-flex align-items-center gap-3 mb-3">
        <button className="btn btn-sm btn-outline-secondary" onClick={() => navigate("/dashboard")}>
          <i className="fa fa-arrow-left me-1" />
          Назад
        </button>
        <div>
          <h5 className="mb-0 fw-semibold">Отпуска и дни рождения</h5>
          <small className="text-muted">
            Каждый отпуск — отдельная запись с датами и ФИО замещающего
          </small>
        </div>
      </div>

      <input
        className="form-control mb-3"
        placeholder="Поиск по ФИО, должности, отпуску или замещающему"
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />

      {loading && (
        <div className="text-center py-5">
          <div className="spinner-border text-secondary" />
        </div>
      )}
      {error && <div className="alert alert-warning">{error}</div>}

      {!loading && !error && (
        <div className="card shadow-sm border-0 rounded-4 overflow-hidden">
          <div className="table-responsive">
            <table className="table mb-0 align-middle">
              <thead style={{ background: "#37474f", color: "white" }}>
                <tr>
                  <th>Сотрудник</th>
                  <th style={{ width: 140 }}>Дата рождения</th>
                  <th>Отпуск и замещающий</th>
                  {canEdit && <th style={{ width: 170 }}>Действия</th>}
                </tr>
              </thead>
              <tbody>
                {visible.length === 0 ? (
                  <tr>
                    <td colSpan={canEdit ? 4 : 3} className="text-center text-muted py-4">
                      Сотрудников нет
                    </td>
                  </tr>
                ) : (
                  visible.flatMap((employee) => {
                    const vacations = employee.vacations.length ? employee.vacations : [null];
                    return vacations.map((vacation, index) => {
                      const status = vacation ? vacationStatus(vacation) : "none";
                      return (
                        <tr key={vacation?.id ?? `employee-${employee.id}`}>
                          <td>
                            {index === 0 && (
                              <>
                                <div className="fw-semibold">{fullName(employee)}</div>
                                {employee.position && <div className="text-muted" style={{ fontSize: 12 }}>{employee.position}</div>}
                              </>
                            )}
                          </td>
                          <td style={{ whiteSpace: "nowrap" }}>
                            {index === 0 && (
                              <>
                                {formatDate(employee.birth_date)}
                                {isBirthdayMonth(employee.birth_date) && (
                                  <i className="fa fa-cake-candles ms-2" style={{ color: "#e91e63" }} title="День рождения в этом месяце" />
                                )}
                              </>
                            )}
                          </td>
                          <td>
                            {vacation ? (
                              <div
                                className="rounded-3 px-3 py-2"
                                style={{
                                  background: status === "now" ? "#fff3cd" : status === "upcoming" ? "#f1f5f9" : "#f8f9fa",
                                  borderLeft: status === "now" ? "4px solid #e6a700" : "4px solid #cbd5e1",
                                }}
                              >
                                <div className="fw-semibold" style={{ fontSize: 13 }}>
                                  {status === "now" && <i className="fa fa-umbrella-beach text-warning me-2" />}
                                  Отпуск: {formatDate(vacation.starts_on)} – {formatDate(vacation.ends_on)}
                                  {status === "now" && <span className="badge text-bg-warning ms-2">Сейчас в отпуске</span>}
                                </div>
                                <div className="text-muted mt-1" style={{ fontSize: 12 }}>
                                  <i className="fa fa-user-group me-1" />
                                  Замещает: <span className="fw-semibold text-dark">{vacation.deputy_fio}</span>
                                </div>
                              </div>
                            ) : (
                              <span className="text-muted">Отпусков нет</span>
                            )}
                            {index === 0 && (employee.legacy_vacations || employee.legacy_deputies) && (
                              <div className="text-muted small mt-1">
                                Старые заметки: {[employee.legacy_vacations, employee.legacy_deputies].filter(Boolean).join(" · ")}
                              </div>
                            )}
                          </td>
                          {canEdit && (
                            <td className="text-nowrap">
                              {index === 0 && (
                                <>
                                  <button
                                    className="btn btn-sm btn-outline-secondary py-0 px-2"
                                    title="Изменить дату рождения"
                                    onClick={() => setBirthdayTarget(employee)}
                                  >
                                    <i className="fa fa-cake-candles" />
                                  </button>
                                  <button
                                    className="btn btn-sm btn-outline-primary py-0 px-2 ms-1"
                                    onClick={() => setVacationTarget({ employee, vacation: null })}
                                  >
                                    <i className="fa fa-plus me-1" />Отпуск
                                  </button>
                                </>
                              )}
                              {vacation && (
                                <>
                                  <button
                                    className="btn btn-sm btn-outline-secondary py-0 px-2 ms-1"
                                    title="Изменить отпуск"
                                    onClick={() => setVacationTarget({ employee, vacation })}
                                  >
                                    <i className="fa fa-pencil" />
                                  </button>
                                  <button
                                    className="btn btn-sm btn-outline-danger py-0 px-2 ms-1"
                                    title="Удалить отпуск"
                                    onClick={() => setDeleteTarget(vacation)}
                                  >
                                    <i className="fa fa-trash" />
                                  </button>
                                </>
                              )}
                            </td>
                          )}
                        </tr>
                      );
                    });
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {birthdayTarget && (
        <BirthdayModal
          employee={birthdayTarget}
          onClose={() => setBirthdayTarget(null)}
          onSaved={(updated) => {
            setRows((current) => current.map((row) => row.id === updated.id ? { ...row, birth_date: updated.birth_date } : row));
            setBirthdayTarget(null);
          }}
        />
      )}
      {vacationTarget && (
        <VacationModal
          employee={vacationTarget.employee}
          vacation={vacationTarget.vacation}
          deputyOptions={[
            ...new Set(
              rows
                .filter((row) => row.id !== vacationTarget.employee.id)
                .map(fullName)
                .filter((name) => name !== "—"),
            ),
          ]}
          onClose={() => setVacationTarget(null)}
          onSaved={(saved) => onVacationSaved(vacationTarget.employee.id, saved)}
        />
      )}
      {deleteTarget && (
        <ConfirmModal
          title="Удалить отпуск?"
          text="Запись об отпуске будет удалена."
          busy={busy}
          onConfirm={() => void removeVacation()}
          onCancel={() => setDeleteTarget(null)}
        />
      )}
    </Layout>
  );
}

function BirthdayModal({
  employee,
  onClose,
  onSaved,
}: {
  employee: StaffCalendarRow;
  onClose: () => void;
  onSaved: (employee: StaffCalendarRow) => void;
}) {
  const [birthDate, setBirthDate] = useState(employee.birth_date ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const save = async () => {
    setSaving(true);
    setError("");
    try {
      onSaved(await updateStaffCalendar(employee.id, {
        ...(birthDate ? { birth_date: birthDate } : { clear_birth_date: true }),
      }));
    } catch (e) {
      setError(errorText(e, "Не удалось сохранить дату рождения"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal show d-block" style={{ background: "rgba(0,0,0,0.45)" }} onClick={onClose}>
      <div className="modal-dialog modal-dialog-centered" onClick={(e) => e.stopPropagation()}>
        <div className="modal-content rounded-4 border-0">
          <div className="modal-header" style={{ background: "#37474f", color: "white" }}>
            <h6 className="modal-title mb-0 fw-semibold">{fullName(employee)} — дата рождения</h6>
            <button type="button" className="btn-close btn-close-white" onClick={onClose} />
          </div>
          <div className="modal-body">
            {error && <div className="alert alert-danger py-2">{error}</div>}
            <DateField value={birthDate} onChange={setBirthDate} />
          </div>
          <div className="modal-footer">
            <button className="btn btn-sm btn-secondary" onClick={onClose}>Отмена</button>
            <button className="btn btn-sm text-white" style={{ background: "#37474f" }} disabled={saving} onClick={() => void save()}>
              {saving && <span className="spinner-border spinner-border-sm me-1" />}
              Сохранить
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function VacationModal({
  employee,
  vacation,
  deputyOptions,
  onClose,
  onSaved,
}: {
  employee: StaffCalendarRow;
  vacation: StaffVacation | null;
  deputyOptions: string[];
  onClose: () => void;
  onSaved: (vacation: StaffVacation) => void;
}) {
  const [startsOn, setStartsOn] = useState(vacation?.starts_on ?? "");
  const [endsOn, setEndsOn] = useState(vacation?.ends_on ?? "");
  const [deputyFio, setDeputyFio] = useState(vacation?.deputy_fio ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const isDeputySelf = deputyFio.trim().replace(/\s+/g, " ").toLocaleLowerCase("ru")
    === fullName(employee).trim().replace(/\s+/g, " ").toLocaleLowerCase("ru");

  const save = async () => {
    if (!startsOn || !endsOn || endsOn < startsOn || !deputyFio.trim()) {
      setError("Укажите даты отпуска (окончание не раньше начала) и ФИО замещающего");
      return;
    }
    if (isDeputySelf) {
      setError("Замещающим не может быть сам сотрудник");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const body: StaffVacationInput = { starts_on: startsOn, ends_on: endsOn, deputy_fio: deputyFio.trim() };
      const saved = vacation
        ? await updateStaffVacation(vacation.id, body)
        : await createStaffVacation(employee.id, body);
      onSaved(saved);
    } catch (e) {
      setError(errorText(e, "Не удалось сохранить отпуск"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="modal show d-block" style={{ background: "rgba(0,0,0,0.45)" }} onClick={onClose}>
      <div className="modal-dialog modal-dialog-centered" onClick={(e) => e.stopPropagation()}>
        <div className="modal-content rounded-4 border-0">
          <div className="modal-header" style={{ background: "#37474f", color: "white" }}>
            <h6 className="modal-title mb-0 fw-semibold">{vacation ? "Изменить отпуск" : "Добавить отпуск"} — {fullName(employee)}</h6>
            <button type="button" className="btn-close btn-close-white" onClick={onClose} />
          </div>
          <div className="modal-body">
            {error && <div className="alert alert-danger py-2">{error}</div>}
            <label className="form-label small fw-semibold">Дата начала</label>
            <div className="mb-3"><DateField value={startsOn} onChange={setStartsOn} /></div>
            <label className="form-label small fw-semibold">Дата окончания</label>
            <div className="mb-3"><DateField value={endsOn} onChange={setEndsOn} /></div>
            <label className="form-label small fw-semibold">ФИО замещающего</label>
            <input className="form-control" list={`staff-deputies-${employee.id}`} value={deputyFio} onChange={(e) => setDeputyFio(e.target.value)} />
            <datalist id={`staff-deputies-${employee.id}`}>
              {deputyOptions.map((name) => <option key={name} value={name} />)}
            </datalist>
          </div>
          <div className="modal-footer">
            <button className="btn btn-sm btn-secondary" onClick={onClose}>Отмена</button>
            <button className="btn btn-sm text-white" style={{ background: "#37474f" }} disabled={saving} onClick={() => void save()}>
              {saving && <span className="spinner-border spinner-border-sm me-1" />}
              Сохранить
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
