export type User = {
  id: string;
  username: string;
  role: "user" | "admin";
  is_active: boolean;
};
export type Question = {
  id: string;
  question: string;
  options: string[];
  related_evidence?: string;
  selection_mode?: "single" | "multiple";
};
export type Answer = {
  id?: string;
  question: string;
  answer: string;
};
export type Message = {
  id: string;
  role: string;
  content: string;
  metadata: {
    questions?: Question[];
    answers?: Answer[];
    error?: {
      retryable: boolean;
    };
    job_id?: string;
  };
};
export type Version = {
  id: string;
  version_number: number;
  source: string;
  review_status: string;
  bpmn: string;
  semantic_issues?: any[];
  validation?: any;
  fixture?: boolean;
};
export type Conversation = {
  id: string;
  title: string;
  status: string;
  active_job_id: string | null;
  current_version_id: string | null;
  current_version: Version | null;
  messages: Message[];
  versions: Version[];
  updated_at: number;
};
