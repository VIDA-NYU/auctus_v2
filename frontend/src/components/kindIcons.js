import { Ban, Calendar, CircleHelp, Globe, Hash, KeyRound, Tags, ToggleLeft, Type } from 'lucide-react'

/** Icon for each column kind (see utils/columnTypes.js). */
export const KIND_ICONS = {
  spatial: Globe,
  temporal: Calendar,
  identifier: KeyRound,
  boolean: ToggleLeft,
  categorical: Tags,
  numeric: Hash,
  text: Type,
  empty: Ban,
  unknown: CircleHelp,
}

/** Icon for a dataset-level data type tag (`types`: "numerical", …). */
export const DATA_TYPE_ICONS = {
  categorical: Tags,
  numerical: Hash,
  spatial: Globe,
  temporal: Calendar,
}
