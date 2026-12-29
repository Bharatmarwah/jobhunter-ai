-- Structure of the live database on 2026-12-27, without data.
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;

--
-- PostgreSQL database dump
--


-- Dumped from database version 16.16 (Debian 16.16-1.pgdg13+1)
-- Dumped by pg_dump version 16.16 (Debian 16.16-1.pgdg13+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: set_updated_at(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.set_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: companies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.companies (
    id bigint NOT NULL,
    name text NOT NULL,
    normalized_name text NOT NULL,
    domain text,
    normalized_domain text,
    website text,
    career_page_url text,
    category text,
    vertical text,
    region text,
    location text,
    yc_batch text,
    team_size integer,
    hiring_status text,
    entry_level boolean,
    priority text,
    one_liner text,
    notes text,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    hiring_roles text[] DEFAULT '{}'::text[] NOT NULL,
    source text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_checked_at timestamp with time zone,
    CONSTRAINT chk_companies_team_size_nonneg CHECK (((team_size IS NULL) OR (team_size >= 0)))
);


--
-- Name: companies_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.companies_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: companies_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.companies_id_seq OWNED BY public.companies.id;


--
-- Name: contacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.contacts (
    id bigint NOT NULL,
    company_id bigint NOT NULL,
    email text NOT NULL,
    full_name text,
    title text,
    email_type text DEFAULT 'general'::text NOT NULL,
    linkedin_url text,
    source text NOT NULL,
    confidence numeric(3,2) NOT NULL,
    verification_status text DEFAULT 'unverified'::text NOT NULL,
    priority text,
    outreach_status text,
    notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_checked_at timestamp with time zone,
    CONSTRAINT chk_contacts_confidence CHECK (((confidence >= (0)::numeric) AND (confidence <= (1)::numeric))),
    CONSTRAINT chk_contacts_email_type CHECK ((email_type = ANY (ARRAY['general'::text, 'contact'::text, 'careers'::text, 'hr_direct'::text, 'founder'::text, 'sales'::text, 'support'::text, 'other'::text]))),
    CONSTRAINT chk_contacts_verification_status CHECK ((verification_status = ANY (ARRAY['unverified'::text, 'verified'::text, 'invalid'::text, 'bounced'::text, 'risky'::text])))
);


--
-- Name: contacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.contacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: contacts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.contacts_id_seq OWNED BY public.contacts.id;


--
-- Name: faculty_contacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.faculty_contacts (
    id bigint NOT NULL,
    name text,
    email text NOT NULL,
    state text,
    city text,
    institute text,
    institute_type text,
    department text,
    research_area text,
    personal_site text,
    priority text,
    status text,
    notes text,
    source_file text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: faculty_contacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.faculty_contacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: faculty_contacts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.faculty_contacts_id_seq OWNED BY public.faculty_contacts.id;


--
-- Name: import_quarantine; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.import_quarantine (
    id bigint NOT NULL,
    source_file text NOT NULL,
    row_number integer NOT NULL,
    reason text NOT NULL,
    raw_payload jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: import_quarantine_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.import_quarantine_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: import_quarantine_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.import_quarantine_id_seq OWNED BY public.import_quarantine.id;


--
-- Name: oauth_tokens; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.oauth_tokens (
    provider text NOT NULL,
    account_email text,
    access_token text NOT NULL,
    refresh_token text,
    token_type text DEFAULT 'Bearer'::text NOT NULL,
    scopes text[] DEFAULT '{}'::text[] NOT NULL,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    user_id text DEFAULT 'default'::text NOT NULL
);


--
-- Name: suppressed_emails; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.suppressed_emails (
    id bigint NOT NULL,
    email text NOT NULL,
    source_file text,
    reason text,
    raw_row text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: suppressed_emails_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.suppressed_emails_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: suppressed_emails_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.suppressed_emails_id_seq OWNED BY public.suppressed_emails.id;


--
-- Name: companies id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.companies ALTER COLUMN id SET DEFAULT nextval('public.companies_id_seq'::regclass);


--
-- Name: contacts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contacts ALTER COLUMN id SET DEFAULT nextval('public.contacts_id_seq'::regclass);


--
-- Name: faculty_contacts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.faculty_contacts ALTER COLUMN id SET DEFAULT nextval('public.faculty_contacts_id_seq'::regclass);


--
-- Name: import_quarantine id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_quarantine ALTER COLUMN id SET DEFAULT nextval('public.import_quarantine_id_seq'::regclass);


--
-- Name: suppressed_emails id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.suppressed_emails ALTER COLUMN id SET DEFAULT nextval('public.suppressed_emails_id_seq'::regclass);


--
-- Name: companies companies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.companies
    ADD CONSTRAINT companies_pkey PRIMARY KEY (id);


--
-- Name: contacts contacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contacts
    ADD CONSTRAINT contacts_pkey PRIMARY KEY (id);


--
-- Name: faculty_contacts faculty_contacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.faculty_contacts
    ADD CONSTRAINT faculty_contacts_pkey PRIMARY KEY (id);


--
-- Name: import_quarantine import_quarantine_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_quarantine
    ADD CONSTRAINT import_quarantine_pkey PRIMARY KEY (id);


--
-- Name: oauth_tokens oauth_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_tokens
    ADD CONSTRAINT oauth_tokens_pkey PRIMARY KEY (user_id, provider);


--
-- Name: suppressed_emails suppressed_emails_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.suppressed_emails
    ADD CONSTRAINT suppressed_emails_pkey PRIMARY KEY (id);


--
-- Name: contacts uq_contacts_company_email; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contacts
    ADD CONSTRAINT uq_contacts_company_email UNIQUE (company_id, email);


--
-- Name: faculty_contacts uq_faculty_contacts_email; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.faculty_contacts
    ADD CONSTRAINT uq_faculty_contacts_email UNIQUE (email);


--
-- Name: suppressed_emails uq_suppressed_emails_email; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.suppressed_emails
    ADD CONSTRAINT uq_suppressed_emails_email UNIQUE (email);


--
-- Name: idx_companies_display_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_companies_display_name_trgm ON public.companies USING gin (name public.gin_trgm_ops);


--
-- Name: idx_companies_hiring_roles_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_companies_hiring_roles_gin ON public.companies USING gin (hiring_roles);


--
-- Name: idx_companies_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_companies_name_trgm ON public.companies USING gin (normalized_name public.gin_trgm_ops);


--
-- Name: idx_companies_normalized_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_companies_normalized_name ON public.companies USING btree (normalized_name);


--
-- Name: idx_companies_region; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_companies_region ON public.companies USING btree (region);


--
-- Name: idx_companies_tags_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_companies_tags_gin ON public.companies USING gin (tags);


--
-- Name: idx_companies_yc_batch; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_companies_yc_batch ON public.companies USING btree (yc_batch);


--
-- Name: idx_contacts_confidence; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contacts_confidence ON public.contacts USING btree (confidence DESC);


--
-- Name: idx_contacts_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contacts_email ON public.contacts USING btree (email);


--
-- Name: idx_contacts_email_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contacts_email_trgm ON public.contacts USING gin (email public.gin_trgm_ops);


--
-- Name: idx_contacts_email_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contacts_email_type ON public.contacts USING btree (email_type);


--
-- Name: idx_contacts_full_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contacts_full_name_trgm ON public.contacts USING gin (full_name public.gin_trgm_ops);


--
-- Name: idx_contacts_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contacts_source ON public.contacts USING btree (source);


--
-- Name: idx_contacts_verification_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_contacts_verification_status ON public.contacts USING btree (verification_status);


--
-- Name: idx_faculty_institute_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_faculty_institute_trgm ON public.faculty_contacts USING gin (institute public.gin_trgm_ops);


--
-- Name: idx_faculty_research_area_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_faculty_research_area_trgm ON public.faculty_contacts USING gin (research_area public.gin_trgm_ops);


--
-- Name: idx_import_quarantine_source_file; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_import_quarantine_source_file ON public.import_quarantine USING btree (source_file);


--
-- Name: idx_suppressed_emails_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_suppressed_emails_trgm ON public.suppressed_emails USING gin (email public.gin_trgm_ops);


--
-- Name: uq_companies_name_when_no_domain; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_companies_name_when_no_domain ON public.companies USING btree (normalized_name) WHERE ((normalized_domain IS NULL) OR (normalized_domain = ''::text));


--
-- Name: uq_companies_normalized_domain; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_companies_normalized_domain ON public.companies USING btree (normalized_domain) WHERE ((normalized_domain IS NOT NULL) AND (normalized_domain <> ''::text));


--
-- Name: uq_import_quarantine_dedupe; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_import_quarantine_dedupe ON public.import_quarantine USING btree (source_file, row_number, reason);


--
-- Name: companies trg_companies_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_companies_updated_at BEFORE UPDATE ON public.companies FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();


--
-- Name: contacts trg_contacts_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_contacts_updated_at BEFORE UPDATE ON public.contacts FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();


--
-- Name: faculty_contacts trg_faculty_contacts_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_faculty_contacts_updated_at BEFORE UPDATE ON public.faculty_contacts FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();


--
-- Name: contacts contacts_company_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.contacts
    ADD CONSTRAINT contacts_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.companies(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--


