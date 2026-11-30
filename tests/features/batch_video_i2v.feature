@e2e @e2e_video
Feature: Generate a clip between named frames
  Scenario: The batch script saves a clip and resumes without another submission
    Given two local frames and a motion prompt
    When the I2V batch script generates their clip
    Then the MP4 has a decodable frame and the batch reports the clip as done
