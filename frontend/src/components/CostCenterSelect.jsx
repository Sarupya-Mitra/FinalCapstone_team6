// Picks the cost center whose budget an invoice or PO is charged to.
import { useEffect, useState } from 'react'
import { adminApi } from '../api/endpoints'

let cache = null

export function useCostCenters() {
  const [list, setList] = useState(cache || [])
  useEffect(() => {
    if (cache) return
    adminApi.costCenters().then((rows) => {
      cache = rows.filter((c) => c.active)
      setList(cache)
    }).catch(() => setList([]))
  }, [])
  return list
}

export default function CostCenterSelect({ value, onChange, disabled, id = 'cost-center' }) {
  const list = useCostCenters()
  return (
    <select id={id} className="field field-sm" value={value ?? ''} disabled={disabled}
      onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}>
      <option value="">No cost center</option>
      {list.map((c) => <option key={c.cost_center_id} value={c.cost_center_id}>{c.code} · {c.name}</option>)}
    </select>
  )
}
