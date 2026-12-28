import test from 'node:test'
import assert from 'node:assert/strict'
import { displayTypes, matchingNames } from '../src/utils/semanticAliases.js'

const aliases = { 'Postal Code': 'US ZIP Code', 'NYC Zip Code': 'US ZIP Code' }
test('legacy URL values highlight and select the canonical type once', () => {
  assert.deepEqual(displayTypes(['Postal Code', 'Year', 'NYC Zip Code'], aliases), ['US ZIP Code', 'Year'])
  assert.deepEqual(displayTypes(['Year']), ['Year'])
})
test('search within the filter accepts old names and display names', () => {
  for (const query of ['postalcode', 'NYC Zip', 'US ZIP']) {
    assert.deepEqual(['Year', 'US ZIP Code'].filter(matchingNames(query, aliases)), ['US ZIP Code'])
  }
})
