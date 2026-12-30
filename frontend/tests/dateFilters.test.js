import test from 'node:test'
import assert from 'node:assert/strict'
import { carryInterpretation, softFilterKeys, withInterpretation } from '../src/utils/interpretation.js'

const initial = withInterpretation(new URLSearchParams('q=taxi'), {
  interpreted: true, topic: 'taxi', filters: { temporal_start: '2010-01-01', temporal_end: '2020-12-31' },
})

for (const [edited, inferred] of [['temporal_start', 'temporal_end'], ['temporal_end', 'temporal_start']]) {
  test(`editing ${edited} keeps only ${inferred} soft`, () => {
    const next = new URLSearchParams('q=taxi')
    next.set(edited, '2019-01-01')
    next.set(inferred, initial.get(inferred))
    const updated = carryInterpretation(initial, next)
    assert.deepEqual(softFilterKeys(updated), [inferred])
    const newQuery = new URLSearchParams(next)
    newQuery.set('q', 'bus')
    newQuery.delete('auto')
    const result = withInterpretation(carryInterpretation(updated, newQuery), {
      interpreted: true, filters: { [edited]: '2018-01-01', [inferred]: initial.get(inferred) },
    })
    assert.equal(result.get(edited), '2019-01-01')
    assert.deepEqual(softFilterKeys(result), [inferred])
  })
}
