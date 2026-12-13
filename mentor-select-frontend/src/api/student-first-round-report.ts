import { requestV2 } from './http'

export type FirstRoundReportStatus =
  | 'ADMITTED'
  | 'NOT_SELECTED'
  | 'NOT_SUBMITTED'
  | 'PENDING'
  | 'CANCELLED'
  | 'DATA_REVIEW'

export interface FirstRoundStudentReportRow {
  student_id: number
  student_number: string
  name: string
  class_name: string
  major: string
  department: string
  status: FirstRoundReportStatus
  status_label: string
  teacher_names: string[]
}

export function getFirstRoundStudentReport(academicYearId: number): Promise<FirstRoundStudentReportRow[]> {
  return requestV2.get('students/first-round-report', {
    params: { academic_year: academicYearId },
  })
}

export function downloadFirstRoundStudentReport(academicYearId: number): Promise<Blob> {
  return requestV2.get('students/first-round-report/export', {
    params: { academic_year: academicYearId },
    responseType: 'blob',
  })
}
