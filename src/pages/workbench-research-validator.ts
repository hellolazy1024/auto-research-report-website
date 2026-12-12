import schema from "../../server/schemas/ResearchContracts.v1.schema.json";
import { createSchemaValidator } from "../json-schema-validator";

/** The generated contract remains the only field/constraint source in the browser. */
export const researchValidator = <T,>(name: keyof typeof schema.$defs) =>
  createSchemaValidator<T>({ ...schema, $ref: `#/$defs/${name}` });
