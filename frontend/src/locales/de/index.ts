// Deutsches Sprachpaket. Jede Datei gehört zu einem Bereich der Oberfläche, damit sich Änderungen nicht in die Quere kommen.
import admin from "./admin";
import cameras from "./cameras";
import data from "./data";
import fields from "./fields";
import people from "./people";
import shell from "./shell";
import work from "./work";

const de: Record<string, string> = { ...data, ...fields, ...shell, ...cameras, ...admin, ...people, ...work };
export default de;
