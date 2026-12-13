import { requestV2 } from './http'

export function downloadAssignmentResults(academicYearId: number): Promise<Blob> {
  return requestV2.get('assignments/admissions/export/', {
    params: { academic_year: academicYearId },
    responseType: 'blob',
  })
}
