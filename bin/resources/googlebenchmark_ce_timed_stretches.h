// Added by Compiler Explorer. This is not part of Google Benchmark.
//
// Compiler Explorer counts hardware events with a perf that runs outside the
// program, and has to know when each benchmark was being timed. This notes when
// the timer starts and stops, and the JSON reporter writes it all at the end of
// its output, as "ce_timed_stretches". The threads that have a timer are given
// a name, which perf records, so that they can be told from any other threads.
#ifndef CE_TIMED_STRETCHES_H_
#define CE_TIMED_STRETCHES_H_

#include <stdint.h>
#include <sys/prctl.h>
#include <time.h>

#include <map>
#include <mutex>
#include <ostream>
#include <string>
#include <utility>
#include <vector>

namespace ce {

// The clock that perf stamps its samples with.
inline int64_t NowNs() {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return static_cast<int64_t>(ts.tv_sec) * 1000000000 + ts.tv_nsec;
}

// The 1.6 patch sets this to false while a MemoryManager counts the benchmark's
// allocations, so that it doesn't count ours too.
inline bool& Recording() {
  static bool recording = true;
  return recording;
}

// Says to perf that this is the thread with the given index in its benchmark.
inline void NameTimedThread(int thread) {
  const std::string name = "ce-timer-" + std::to_string(thread);
  prctl(PR_SET_NAME, name.c_str(), 0, 0, 0);
}

// When the timer of one thread ran. Not shared between threads.
class TimedStretches {
 public:
  typedef std::pair<int64_t, int64_t> Stretch;

  // Call these just outside what the timer measures.
  void Start() { start_ns_ = NowNs(); }
  void Stop() {
    if (!Recording()) return;
    const int64_t stop_ns = NowNs();
    if (stop_ns - start_ns_ < kMinStretchNs)
      short_ns_ += stop_ns - start_ns_;
    else if (stretches_.size() < kMaxStretches)
      stretches_.push_back(Stretch(start_ns_, stop_ns));
  }

  // Returns how many stretches it added, which is at most `room`.
  size_t Append(const TimedStretches& other, size_t room) {
    short_ns_ += other.short_ns_;
    size_t i = 0;
    for (; i < other.stretches_.size() && i < room &&
           stretches_.size() < kMaxStretches;
         ++i)
      stretches_.push_back(other.stretches_[i]);
    return i;
  }

  void Print(std::ostream& out) const {
    out << "\"short_ns\": " << short_ns_ << ", \"stretches\": [";
    for (size_t i = 0; i < stretches_.size(); ++i)
      out << (i ? ", " : "") << "[" << stretches_[i].first << ", "
          << stretches_[i].second << "]";
    out << "]";
  }

 private:
  // perf takes a sample every millisecond, so a shorter stretch than this may
  // not have a whole sample in it. Leaving those out also keeps a benchmark
  // that pauses its timer in every iteration from filling the log.
  static const int64_t kMinStretchNs = 2000000;
  static const size_t kMaxStretches = 1000;

  int64_t start_ns_ = 0;
  // The total length of the stretches that were left out for being short.
  int64_t short_ns_ = 0;
  std::vector<Stretch> stretches_;
};

// Every run of every benchmark in the program, by its run_name and the index of
// its thread.
class TimedStretchesLog {
 public:
  static TimedStretchesLog& Get() {
    static TimedStretchesLog* log = new TimedStretchesLog;
    return *log;
  }

  void Add(const std::string& run_name, int thread,
           const TimedStretches& stretches) {
    std::lock_guard<std::mutex> lock(mutex_);
    room_ -= log_[std::make_pair(run_name, thread)].Append(stretches, room_);
  }

  // `quote` makes a JSON string of a name.
  template <typename Quote>
  void Print(std::ostream& out, Quote quote) {
    std::lock_guard<std::mutex> lock(mutex_);
    out << "  \"ce_timed_stretches\": [";
    const char* separator = "\n";
    for (Log::const_iterator it = log_.begin(); it != log_.end(); ++it) {
      out << separator << "    {\"run_name\": " << quote(it->first.first)
          << ", \"thread\": " << it->first.second << ", ";
      it->second.Print(out);
      out << "}";
      separator = ",\n";
    }
    out << "\n  ]";
  }

 private:
  typedef std::map<std::pair<std::string, int>, TimedStretches> Log;

  std::mutex mutex_;
  Log log_;
  // How many more stretches may be added. Compiler Explorer drops results that
  // are too big.
  size_t room_ = 20000;
};

}  // namespace ce

#endif  // CE_TIMED_STRETCHES_H_
